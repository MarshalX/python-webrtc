//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_PIXEL_FORMAT_H_
#define PYTHON_WEBRTC_MEDIA_PIXEL_FORMAT_H_

#include <cstdint>
#include <string>
#include <vector>

namespace python_webrtc {

  inline constexpr int kEightBit = 8;

  struct PixelFormat {
    enum class Layout : uint8_t { I420, I422, I444, NV12, RGB };

    const char *name;
    Layout layout;
    int bits;
    bool alpha;
    bool redFirst;

    struct Plane {
      int sampleBytes;
      int subsamplingX;
      int subsamplingY;

      [[nodiscard]] int SamplesPerRow(int width) const;

      [[nodiscard]] int Rows(int height) const;
    };

    [[nodiscard]] std::vector<Plane> Planes() const;

    static const PixelFormat &Parse(const std::string &name);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_PIXEL_FORMAT_H_
