//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "track_generator.h"

#include <climits>
#include <cstdint>
#include <cstring>
#include <string>
#include <string_view>

#include <api/audio/audio_frame.h>
#include <api/audio/audio_view.h>
#include <api/units/timestamp.h>
#include <api/video/video_frame.h>
#include <rtc_base/crypto_random.h>
#include <rtc_base/time_utils.h>

#include "../exceptions.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"

namespace python_webrtc {

  namespace {

    // libwebrtc: it takes audio in 10 ms frames
    constexpr int kAudioFramesPerSecond = 100;
    constexpr int kAudioFrameMs = 1000 / kAudioFramesPerSecond;
    constexpr int kBitsPerSample = sizeof(int16_t) * CHAR_BIT;
    // libwebrtc: its resampler crashes on rates much lower than its native ones
    constexpr int kMinSampleRate = 8000;
    constexpr int kMaxSampleRate = 384000;

    struct AudioFormat {
      int sampleRate;
      size_t channels;
    };

    // libwebrtc: the checks of an AudioFrame abort on more than it holds
    bool FitsAudioFrame(AudioFormat format) {
      const auto [sampleRate, channels] = format;
      if (sampleRate < kMinSampleRate || sampleRate > kMaxSampleRate) {
        return false;
      }
      if (channels == 0 || channels > webrtc::kMaxNumberOfAudioChannels) {
        return false;
      }
      const auto longestChunk = static_cast<size_t>((sampleRate + kAudioFramesPerSecond - 1) / kAudioFramesPerSecond);
      return longestChunk * channels <= webrtc::AudioFrame::kMaxDataSizeSamples;
    }

  } // namespace

  TrackGenerator::TrackGenerator(const std::string &kind)
      : _factory(PeerConnectionFactory::GetOrCreateDefault()), _video(kind == "video") {
    if (kind != "video" && kind != "audio") {
      throw pybind11::type_error("The kind must be 'audio' or 'video', not '" + kind + "'");
    }
    webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> track;
    if (_video) {
      _videoSource = webrtc::make_ref_counted<RTCVideoTrackSource>(false, std::nullopt);
      track = _factory->factory()->CreateVideoTrack(_videoSource, webrtc::CreateRandomUuid());
    } else {
      _audioSource = webrtc::make_ref_counted<RTCAudioTrackSource>();
      track = _factory->factory()->CreateAudioTrack(webrtc::CreateRandomUuid(), _audioSource.get());
    }
    TrackDevice::Register(track.get(), _device);
    _track = MediaStreamTrack::registry().GetOrCreate(_factory, track);
  }

  void TrackGenerator::Init(pybind11::module &m) {
    pybind11::class_<TrackGenerator, std::shared_ptr<TrackGenerator>>(m, "TrackGenerator")
        .def_property_readonly("_id", &TrackGenerator::Id)
        .def(pybind11::init(nogil_factory(+[](const std::string &kind) { return TrackGenerator::Create(kind); })),
             pybind11::arg("kind"))
        .def_property_readonly("track", nogil_fn(&TrackGenerator::GetTrack))
        .def_property_readonly("kind", &TrackGenerator::GetKind)
        .def_property_readonly("live", nogil_fn(&TrackGenerator::GetLive))
        .def_property("muted", nogil_fn(&TrackGenerator::GetMuted), nogil_fn(&TrackGenerator::SetMuted))
        .def("writeVideo", &TrackGenerator::WriteVideo, nogil(), pybind11::arg("buffer"), pybind11::arg("timestampUs"),
             pybind11::arg("rotation"))
        .def("writeAudio", &TrackGenerator::WriteAudio, pybind11::arg("samples"), pybind11::arg("sampleRate"),
             pybind11::arg("channels"), pybind11::arg("frames"))
        .def("close", &TrackGenerator::Close, nogil());
  }

  bool TrackGenerator::GetLive() {
    const bool ended = _video ? _videoSource->state() == webrtc::MediaSourceInterface::kEnded
                              : _audioSource->state() == webrtc::MediaSourceInterface::kEnded;
    return !ended && _device->AnyLive();
  }

  bool TrackGenerator::GetMuted() {
    return _muted;
  }

  void TrackGenerator::SetMuted(bool muted) {
    const std::scoped_lock lock(_mutingMutex);
    _muted = muted;
    _track->SetMuted(muted);
  }

  void TrackGenerator::WriteVideo(const std::shared_ptr<VideoFrameBuffer> &buffer, int64_t timestampUs, int rotation) {
    if (!_video) {
      throw pybind11::type_error("An audio generator takes AudioData");
    }
    if (!GetLive() || _muted) {
      return;
    }
    const std::scoped_lock lock(_videoMutex);
    // libwebrtc: encoders take a capture time on the system clock, sinks see the timestamp of the application
    int64_t captureUs = _aligner.TranslateTimestamp(timestampUs, webrtc::TimeMicros());
    // libwebrtc: encoders drop a frame whose capture millisecond isn't after the previous one's
    if (captureUs / webrtc::kNumMicrosecsPerMillisec <= _lastCaptureMs) {
      captureUs = (_lastCaptureMs + 1) * webrtc::kNumMicrosecsPerMillisec;
    }
    _lastCaptureMs = captureUs / webrtc::kNumMicrosecsPerMillisec;
    auto frame = webrtc::VideoFrame::Builder()
                     .set_video_frame_buffer(buffer->ToWebrtc())
                     .set_timestamp_us(captureUs)
                     .set_presentation_timestamp(webrtc::Timestamp::Micros(timestampUs))
                     .set_rotation(static_cast<webrtc::VideoRotation>(rotation))
                     .build();
    _videoSource->PushFrame(frame);
  }

  void TrackGenerator::WriteAudio(const pybind11::bytes &interleavedPcm16, int sampleRate, size_t channels,
                                  size_t frames) {
    if (_video) {
      throw pybind11::type_error("A video generator takes VideoFrame");
    }
    if (!FitsAudioFrame({.sampleRate = sampleRate, .channels = channels})) {
      throw pybind11::value_error(
          "Audio of " + std::to_string(channels) + " channels at " + std::to_string(sampleRate) +
          " Hz isn't supported: up to " + std::to_string(webrtc::kMaxNumberOfAudioChannels) + " channels from " +
          std::to_string(kMinSampleRate) + " to " + std::to_string(kMaxSampleRate) + " Hz, and " +
          std::to_string(webrtc::AudioFrame::kMaxDataSizeSamples) + " samples every 10 ms");
    }
    const std::string_view data = interleavedPcm16;
    if (frames > data.size() || data.size() != frames * channels * sizeof(int16_t)) {
      throw pybind11::value_error("The samples don't have the given number of frames");
    }
    const gil_release release;
    if (!GetLive() || _muted) {
      return;
    }
    const std::scoped_lock lock(_audioMutex);
    if (sampleRate != _pendingRate || channels != _pendingChannels) {
      _pendingSamples.clear();
      _pendingRate = sampleRate;
      _pendingChannels = channels;
      _hundredthsOfSampleOwed = 0;
    }
    const size_t offset = _pendingSamples.size();
    _pendingSamples.resize(offset + (frames * channels));
    std::memcpy(_pendingSamples.data() + offset, data.data(), data.size());

    size_t sent = 0;
    int64_t captureTimeMs = webrtc::TimeMillis();
    while (true) {
      const int hundredthsOfSample = sampleRate + _hundredthsOfSampleOwed;
      const auto chunkFrames = static_cast<size_t>(hundredthsOfSample / kAudioFramesPerSecond);
      const size_t chunk = chunkFrames * channels;
      if (_pendingSamples.size() - sent < chunk) {
        break;
      }
      _audioSource->PushSamples(_pendingSamples.data() + sent, kBitsPerSample, sampleRate, channels, chunkFrames,
                                captureTimeMs);
      _hundredthsOfSampleOwed = hundredthsOfSample % kAudioFramesPerSecond;
      sent += chunk;
      captureTimeMs += kAudioFrameMs;
    }
    _pendingSamples.erase(_pendingSamples.begin(), _pendingSamples.begin() + static_cast<std::ptrdiff_t>(sent));
  }

  void TrackGenerator::Close() {
    BlockingCallOn(_factory->signalingThread(), [this]() {
      if (_video) {
        _videoSource->EndOnSignalingThread();
      } else {
        _audioSource->EndOnSignalingThread();
      }
    });
  }

} // namespace python_webrtc
