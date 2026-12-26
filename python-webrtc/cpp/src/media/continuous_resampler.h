//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_CONTINUOUS_RESAMPLER_H_
#define PYTHON_WEBRTC_MEDIA_CONTINUOUS_RESAMPLER_H_

#include <cstddef>
#include <cstdint>
#include <memory>
#include <vector>

namespace python_webrtc {

  class ContinuousResampler {
  public:
    static constexpr int kOutputRate = 48000;

    struct Input {
      int rate;
      size_t channels;

      bool operator==(const Input &) const = default;
    };

    explicit ContinuousResampler(Input input);
    ~ContinuousResampler();

    ContinuousResampler(const ContinuousResampler &) = delete;
    ContinuousResampler &operator=(const ContinuousResampler &) = delete;

    [[nodiscard]] bool Takes(const Input &input) const { return input == _input; }

    std::vector<int16_t> ResampleTenMs(const std::vector<int16_t> &samples);

  private:
    class Channel;

    const Input _input;
    std::vector<std::unique_ptr<Channel>> _channels;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_CONTINUOUS_RESAMPLER_H_
