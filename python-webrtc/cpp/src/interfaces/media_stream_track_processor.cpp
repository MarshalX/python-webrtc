//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "media_stream_track_processor.h"

#include <algorithm>
#include <cstring>

#include <rtc_base/time_utils.h>

#include "../utils/buffer.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"

namespace python_webrtc {

  MediaStreamTrackProcessor::MediaStreamTrackProcessor(std::shared_ptr<MediaStreamTrack> track, size_t maxBufferSize)
      : _trackWrapper(std::move(track)), _factory(_trackWrapper->factory()), _track(_trackWrapper->track()),
        _video(_track->kind() == webrtc::MediaStreamTrackInterface::kVideoKind),
        _queue(std::max<size_t>(1, maxBufferSize)) {}

  std::shared_ptr<MediaStreamTrackProcessor>
  MediaStreamTrackProcessor::Create(const std::shared_ptr<MediaStreamTrack> &track, size_t maxBufferSize) {
    auto processor = NativeObject::Create(track, maxBufferSize);
    if (!track->ended()) {
      processor->Attach();
    }
    // race: added once the sink is attached, so that an end meanwhile detaches it
    track->AddEndObserver(processor);
    return processor;
  }

  MediaStreamTrackProcessor::~MediaStreamTrackProcessor() {
    Detach();
  }

  void MediaStreamTrackProcessor::Init(pybind11::module &m) {
    DefineBinding(pybind11::class_<MediaStreamTrackProcessor, Binding, std::shared_ptr<MediaStreamTrackProcessor>>(
                      m, "MediaStreamTrackProcessor"))
        .def_property_readonly("_id", &MediaStreamTrackProcessor::Id)
        .def(pybind11::init(nogil_factory(&MediaStreamTrackProcessor::Create)), pybind11::arg("track"),
             pybind11::arg("maxBufferSize"))
        .def("readVideo", &MediaStreamTrackProcessor::ReadVideo)
        .def("readAudio", &MediaStreamTrackProcessor::ReadAudio)
        .def("cancel", &MediaStreamTrackProcessor::Cancel, nogil())
        .def("_ackWakeup", &MediaStreamTrackProcessor::AckWakeup, nogil())
        .def_property_readonly("ended", nogil_fn(&MediaStreamTrackProcessor::GetEnded))
        .def_property_readonly("totalFrames", &MediaStreamTrackProcessor::GetTotalFrames)
        .def_property_readonly("discardedFrames", &MediaStreamTrackProcessor::GetDiscardedFrames);
  }

  void MediaStreamTrackProcessor::Attach() {
    const std::scoped_lock lock(_attachMutex);
    if (_sinkAttached) {
      return;
    }
    if (_video) {
      dynamic_cast<webrtc::VideoTrackInterface *>(_track.get())->AddOrUpdateSink(this, webrtc::VideoSinkWants());
    } else {
      dynamic_cast<webrtc::AudioTrackInterface *>(_track.get())->AddSink(this);
    }
    _sinkAttached = true;
  }

  void MediaStreamTrackProcessor::Detach() {
    const std::scoped_lock lock(_attachMutex);
    if (!_sinkAttached) {
      return;
    }
    // libwebrtc: a sink isn't called anymore once RemoveSink() returns
    if (_video) {
      dynamic_cast<webrtc::VideoTrackInterface *>(_track.get())->RemoveSink(this);
    } else {
      dynamic_cast<webrtc::AudioTrackInterface *>(_track.get())->RemoveSink(this);
    }
    _sinkAttached = false;
  }

  void MediaStreamTrackProcessor::Push(Item item) {
    if (_queue.Push(std::move(item))) {
      Emit("_ready");
    }
  }

  void MediaStreamTrackProcessor::OnFrame(const webrtc::VideoFrame &frame) {
    int64_t timestampUs = frame.timestamp_us();
    const bool received = frame.rtp_timestamp() != 0;
    if (received) {
      // libwebrtc: the render times of received frames may repeat, so the time comes from RTP
      const int64_t rtpTicks = _rtpUnwrapper.Unwrap(frame.rtp_timestamp());
      if (!_firstReceived) {
        _firstReceived = ReceivedTime{.timestampUs = timestampUs, .rtpTicks = rtpTicks};
      }
      constexpr int64_t kRtpTicksPerMs = 90;
      const int64_t ticksSinceFirst = rtpTicks - _firstReceived->rtpTicks;
      timestampUs = _firstReceived->timestampUs + (ticksSinceFirst * webrtc::kNumMicrosecsPerMillisec / kRtpTicksPerMs);
    } else if (frame.presentation_timestamp()) {
      timestampUs = frame.presentation_timestamp()->us();
    }
    Push(VideoItem{.buffer = frame.video_frame_buffer(),
                   .timestampUs = timestampUs,
                   .rotation = static_cast<int>(frame.rotation()),
                   .rtpTimestamp = frame.rtp_timestamp()});
  }

  void MediaStreamTrackProcessor::OnData(const void *audioData, int bitsPerSample, int sampleRate, size_t channels,
                                         size_t frames) {
    OnData(audioData, bitsPerSample, sampleRate, channels, frames, std::nullopt);
  }

  void MediaStreamTrackProcessor::OnData(const void *audioData, int bitsPerSample, int sampleRate, size_t channels,
                                         size_t frames, std::optional<int64_t> /*absoluteCaptureTimestampMs*/) {
    const size_t size = frames * channels * (bitsPerSample / 8);
    std::vector<uint8_t> data(size);
    std::memcpy(data.data(), audioData, size);
    Push(AudioItem{.data = std::move(data),
                   .bitsPerSample = bitsPerSample,
                   .sampleRate = sampleRate,
                   .channels = channels,
                   .frames = frames,
                   .timestampUs = webrtc::TimeMicros()});
  }

  void MediaStreamTrackProcessor::OnTrackEnded() {
    if (_queue.End()) {
      Emit("_ready");
    }
  }

  void MediaStreamTrackProcessor::Cancel() {
    _queue.End();
    Detach();
  }

  void MediaStreamTrackProcessor::AckWakeup() {
    _queue.AcknowledgeWake();
  }

  std::optional<WakingQueue<MediaStreamTrackProcessor::Item>::Popped> MediaStreamTrackProcessor::Pop() {
    const gil_release release;
    auto popped = _queue.Pop();
    if (!popped && _queue.Ended()) {
      // race: detached here, as OnTrackEnded() runs on the thread that ended the track
      Detach();
    }
    return popped;
  }

  pybind11::object MediaStreamTrackProcessor::ReadVideo() {
    auto popped = Pop();
    if (!popped) {
      return pybind11::none();
    }
    auto &video = std::get<VideoItem>(popped->item);
    std::shared_ptr<VideoFrameBuffer> buffer;
    {
      const gil_release release;
      buffer = VideoFrameBuffer::FromWebrtc(video.buffer);
    }
    return pybind11::make_tuple(buffer, video.timestampUs, video.rotation, video.rtpTimestamp);
  }

  pybind11::object MediaStreamTrackProcessor::ReadAudio() {
    auto popped = Pop();
    if (!popped) {
      return pybind11::none();
    }
    auto &audio = std::get<AudioItem>(popped->item);
    const pybind11::bytes data = Bytes(audio.data.data(), audio.data.size());
    return pybind11::make_tuple(data, audio.bitsPerSample, audio.sampleRate, audio.channels, audio.frames,
                                audio.timestampUs, popped->droppedCount);
  }

} // namespace python_webrtc
