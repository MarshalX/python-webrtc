//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "continuous_resampler.h"

#include <algorithm>

#include <common_audio/include/audio_util.h>
#include <common_audio/resampler/sinc_resampler.h>

namespace python_webrtc {

  namespace {

    constexpr size_t kTenMsFrames = ContinuousResampler::kOutputRate / 100;

  } // namespace

  class ContinuousResampler::Channel : public webrtc::SincResamplerCallback {
  public:
    explicit Channel(int inputRate)
        : _pending(kSilenceAhead, 0.0F),
          _resampler(static_cast<double>(inputRate) / kOutputRate, kFramesPerRequest, this) {}

    void Push(const std::vector<int16_t> &samples, size_t channel, size_t channels) {
      for (size_t i = channel; i < samples.size(); i += channels) {
        _pending.push_back(samples[i]);
      }
    }

    void Pull(std::vector<float> &output) { _resampler.Resample(output.size(), output.data()); }

    void Run(size_t frames, float *destination) override {
      const size_t taken = std::min(frames, _pending.size());
      const auto end = _pending.begin() + static_cast<std::ptrdiff_t>(taken);
      std::fill(std::copy(_pending.begin(), end, destination), destination + frames, 0.0F);
      _pending.erase(_pending.begin(), end);
    }

  private:
    static constexpr size_t kFramesPerRequest = 64;
    static constexpr size_t kFramesReadAhead = webrtc::SincResampler::kKernelSize / 2;
    static constexpr size_t kMaxFramesOwedByTheSource = 1;
    static constexpr size_t kSilenceAhead = kFramesPerRequest + kFramesReadAhead + kMaxFramesOwedByTheSource;

    std::vector<float> _pending;
    webrtc::SincResampler _resampler;
  };

  ContinuousResampler::ContinuousResampler(Input input) : _input(input) {
    for (size_t i = 0; i < input.channels; ++i) {
      _channels.push_back(std::make_unique<Channel>(input.rate));
    }
  }

  ContinuousResampler::~ContinuousResampler() = default;

  std::vector<int16_t> ContinuousResampler::ResampleTenMs(const std::vector<int16_t> &samples) {
    std::vector<int16_t> output(kTenMsFrames * _channels.size());
    std::vector<float> resampled(kTenMsFrames);
    for (size_t channel = 0; channel < _channels.size(); ++channel) {
      _channels[channel]->Push(samples, channel, _channels.size());
      _channels[channel]->Pull(resampled);
      for (size_t i = 0; i < kTenMsFrames; ++i) {
        output[(i * _channels.size()) + channel] = webrtc::FloatS16ToS16(resampled[i]);
      }
    }
    return output;
  }

} // namespace python_webrtc
