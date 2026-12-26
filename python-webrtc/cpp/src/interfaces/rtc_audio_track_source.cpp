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
#include <utility>
#include <vector>

#include <rtc_base/time_utils.h>

#include "../media/local_audio_sink.h"

namespace python_webrtc {

  namespace {

    // beyond these libwebrtc drops the audio a sender gets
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

    // as the Web Audio API mixes a layout it has no speakers for
    std::vector<int16_t> FirstChannels(const std::vector<int16_t> &samples, size_t channels, size_t kept) {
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

  void RTCAudioTrackSource::End() {
    if (!_ended.exchange(true)) {
      FireOnChanged();
    }
  }

  void RTCAudioTrackSource::PushSamples(const void *samples, int bitsPerSample, int sampleRate, size_t channels,
                                        size_t frames, int64_t captureTimeMs) {
    const std::scoped_lock lock(_sinkMutex);
    const bool encodable = IsEncodableRate(sampleRate) && IsEncodableLayout(channels);
    std::vector<int16_t> encoded;
    int encodedRate = sampleRate;
    size_t encodedChannels = channels;
    size_t encodedFrames = frames;
    for (auto *sink : _sinks) {
      if (encodable || LocalAudioSink::Is(*sink)) {
        sink->OnData(samples, bitsPerSample, sampleRate, channels, frames, captureTimeMs);
        continue;
      }
      if (encoded.empty()) {
        encoded.assign(static_cast<const int16_t *>(samples),
                       static_cast<const int16_t *>(samples) + (frames * channels));
        if (!IsEncodableLayout(channels)) {
          encodedChannels = 2;
          encoded = FirstChannels(encoded, channels, encodedChannels);
        }
        if (!HasEvenTenMsFrames(sampleRate)) {
          const ContinuousResampler::Input input{.rate = sampleRate, .channels = encodedChannels};
          if (!_unevenRateResampler || !_unevenRateResampler->Takes(input)) {
            _unevenRateResampler = std::make_unique<ContinuousResampler>(input);
          }
          encoded = _unevenRateResampler->ResampleTenMs(encoded);
          encodedRate = ContinuousResampler::kOutputRate;
          encodedFrames = encoded.size() / encodedChannels;
        } else if (!IsEncodableRate(sampleRate)) {
          encodedRate = kResampledRate;
          encodedFrames = static_cast<size_t>(encodedRate / kChunksPerSecond);
          std::vector<int16_t> resampled(encodedFrames * encodedChannels);
          _resampler.Resample(webrtc::InterleavedView<const int16_t>(encoded.data(), frames, encodedChannels),
                              webrtc::InterleavedView<int16_t>(resampled.data(), encodedFrames, encodedChannels));
          encoded = std::move(resampled);
        }
      }
      sink->OnData(encoded.data(), bitsPerSample, encodedRate, encodedChannels, encodedFrames, captureTimeMs);
    }
  }

  void RTCAudioTrackSource::StartMicrophone() {
    constexpr int sampleRate = 48000;
    constexpr auto interval = std::chrono::milliseconds(10);
    constexpr size_t frames = sampleRate * interval.count() / 1000;
    constexpr int bitsPerSample = 16;
    // quiet noise (within 256 of silence), from a linear congruential generator (Numerical Recipes constants)
    constexpr uint32_t multiplier = 1664525;
    constexpr uint32_t increment = 1013904223;
    constexpr int seedShift = 16;
    constexpr int amplitude = 256;
    // the thread never holds a reference to the source, so the source isn't destroyed on it
    auto tick = [this, samples = std::vector<int16_t>(frames), seed = uint32_t{1}]() mutable {
      for (auto &sample : samples) {
        seed = (seed * multiplier) + increment;
        sample = static_cast<int16_t>((static_cast<int32_t>(seed >> seedShift) % (2 * amplitude)) - amplitude);
      }
      PushSamples(samples.data(), bitsPerSample, sampleRate, 1, frames, webrtc::TimeMillis());
    };
    _control = std::make_shared<SourceControl>();
    _control->microphone = true;
    _microphone.Start(interval, std::move(tick));
  }

} // namespace python_webrtc
