//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_audio_track_source.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <utility>
#include <vector>

#include <rtc_base/time_utils.h>

#include "../media/local_audio_sink.h"

namespace python_webrtc {

  namespace {

    // libwebrtc: it drops the audio a sender gets beyond these
    constexpr int kMaxEncodableRate = 192000;
    constexpr int kResampledRate = ContinuousResampler::kOutputRate;
    constexpr int kChunksPerSecond = 100;

    bool HasEvenTenMsFrames(int sampleRate) {
      return sampleRate % kChunksPerSecond == 0;
    }

    bool IsEncodableRate(int sampleRate) {
      return sampleRate <= kMaxEncodableRate && HasEvenTenMsFrames(sampleRate);
    }

    bool IsEncodableLayout(size_t channels) {
      constexpr std::array<size_t, 5> layouts{1, 2, 4, 6, 8};
      return std::ranges::find(layouts, channels) != layouts.end();
    }

    // spec: the Web Audio API mixes a layout it has no speakers for this way
    std::vector<int16_t> KeepFirstChannels(const std::vector<int16_t> &samples, size_t channels, size_t kept) {
      std::vector<int16_t> mixed;
      mixed.reserve(samples.size() / channels * kept);
      for (size_t frame = 0; frame < samples.size(); frame += channels) {
        const auto first = samples.begin() + static_cast<std::ptrdiff_t>(frame);
        mixed.insert(mixed.end(), first, first + static_cast<std::ptrdiff_t>(kept));
      }
      return mixed;
    }

  } // namespace

  webrtc::MediaSourceInterface::SourceState RTCAudioTrackSource::state() const {
    return _ended ? webrtc::MediaSourceInterface::SourceState::kEnded
                  : webrtc::MediaSourceInterface::SourceState::kLive;
  }

  bool RTCAudioTrackSource::remote() const {
    return false;
  }

  void RTCAudioTrackSource::AddSink(webrtc::AudioTrackSinkInterface *sink) {
    const std::scoped_lock lock(_sinkMutex);
    if (std::ranges::find(_sinks, sink) == _sinks.end()) {
      _sinks.push_back(sink);
    }
  }

  void RTCAudioTrackSource::RemoveSink(webrtc::AudioTrackSinkInterface *sink) {
    const std::scoped_lock lock(_sinkMutex);
    std::erase(_sinks, sink);
  }

  void RTCAudioTrackSource::EndOnSignalingThread() {
    if (!_ended.exchange(true)) {
      FireOnChanged();
    }
  }

  void RTCAudioTrackSource::PushSamples(const void *samples, int bitsPerSample, int sampleRate, size_t channels,
                                        size_t frames, int64_t captureTimeMs) {
    const std::scoped_lock lock(_sinkMutex);
    const bool encodable = IsEncodableRate(sampleRate) && IsEncodableLayout(channels);
    std::optional<EncodableSamples> converted;
    for (auto *sink : _sinks) {
      if (encodable || LocalAudioSink::Is(*sink)) {
        sink->OnData(samples, bitsPerSample, sampleRate, channels, frames, captureTimeMs);
        continue;
      }
      if (!converted) {
        converted = ToEncodable(static_cast<const int16_t *>(samples), sampleRate, channels, frames);
      }
      sink->OnData(converted->samples.data(), bitsPerSample, converted->sampleRate, converted->channels,
                   converted->frames, captureTimeMs);
    }
  }

  RTCAudioTrackSource::EncodableSamples RTCAudioTrackSource::ToEncodable(const int16_t *samples, int sampleRate,
                                                                         size_t channels, size_t frames) {
    EncodableSamples encodable{.samples = std::vector<int16_t>(samples, samples + (frames * channels)),
                               .sampleRate = sampleRate,
                               .channels = channels,
                               .frames = frames};
    if (!IsEncodableLayout(channels)) {
      encodable.channels = 2;
      encodable.samples = KeepFirstChannels(encodable.samples, channels, encodable.channels);
    }

    if (!HasEvenTenMsFrames(sampleRate)) {
      const ContinuousResampler::Input input{.rate = sampleRate, .channels = encodable.channels};
      if (!_unevenRateResampler || !_unevenRateResampler->Takes(input)) {
        _unevenRateResampler = std::make_unique<ContinuousResampler>(input);
      }
      encodable.samples = _unevenRateResampler->ResampleTenMs(encodable.samples);
      encodable.sampleRate = ContinuousResampler::kOutputRate;
      encodable.frames = encodable.samples.size() / encodable.channels;
    } else if (!IsEncodableRate(sampleRate)) {
      encodable.sampleRate = kResampledRate;
      encodable.frames = static_cast<size_t>(kResampledRate / kChunksPerSecond);
      std::vector<int16_t> resampled(encodable.frames * encodable.channels);
      _resampler.Resample(webrtc::InterleavedView<const int16_t>(encodable.samples.data(), frames, encodable.channels),
                          webrtc::InterleavedView<int16_t>(resampled.data(), encodable.frames, encodable.channels));
      encodable.samples = std::move(resampled);
    }
    return encodable;
  }

  void RTCAudioTrackSource::StartMicrophone() {
    constexpr int sampleRate = 48000;
    constexpr auto interval = std::chrono::milliseconds(10);
    constexpr size_t frames = sampleRate * interval.count() / 1000;
    constexpr int bitsPerSample = 16;
    constexpr uint32_t numericalRecipesMultiplier = 1664525;
    constexpr uint32_t numericalRecipesIncrement = 1013904223;
    constexpr int seedShift = 16;
    constexpr int quietAmplitude = 256;
    // race: the thread holds no reference to the source, so the source isn't destroyed on it
    auto pushNoise = [this, samples = std::vector<int16_t>(frames), seed = uint32_t{1}]() mutable {
      for (auto &sample : samples) {
        seed = (seed * numericalRecipesMultiplier) + numericalRecipesIncrement;
        sample =
            static_cast<int16_t>((static_cast<int32_t>(seed >> seedShift) % (2 * quietAmplitude)) - quietAmplitude);
      }
      PushSamples(samples.data(), bitsPerSample, sampleRate, 1, frames, webrtc::TimeMillis());
    };
    _device = std::make_shared<TrackDevice>(TrackDevice::Kind::kMicrophone);
    _microphone.Start(interval, std::move(pushNoise));
  }

} // namespace python_webrtc
