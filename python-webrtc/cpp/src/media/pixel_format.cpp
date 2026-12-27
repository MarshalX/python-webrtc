//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "pixel_format.h"

#include <array>
#include <string>
#include <vector>

#include <pybind11/pybind11.h>

namespace python_webrtc {

  namespace {

    using Layout = PixelFormat::Layout;

    const auto FORMATS = std::to_array<PixelFormat>({
        {.name = "I420", .layout = Layout::I420, .bits = 8, .alpha = false, .redFirst = false},
        {.name = "I420P10", .layout = Layout::I420, .bits = 10, .alpha = false, .redFirst = false},
        {.name = "I420P12", .layout = Layout::I420, .bits = 12, .alpha = false, .redFirst = false},
        {.name = "I420A", .layout = Layout::I420, .bits = 8, .alpha = true, .redFirst = false},
        {.name = "I420AP10", .layout = Layout::I420, .bits = 10, .alpha = true, .redFirst = false},
        {.name = "I420AP12", .layout = Layout::I420, .bits = 12, .alpha = true, .redFirst = false},
        {.name = "I422", .layout = Layout::I422, .bits = 8, .alpha = false, .redFirst = false},
        {.name = "I422P10", .layout = Layout::I422, .bits = 10, .alpha = false, .redFirst = false},
        {.name = "I422P12", .layout = Layout::I422, .bits = 12, .alpha = false, .redFirst = false},
        {.name = "I422A", .layout = Layout::I422, .bits = 8, .alpha = true, .redFirst = false},
        {.name = "I422AP10", .layout = Layout::I422, .bits = 10, .alpha = true, .redFirst = false},
        {.name = "I422AP12", .layout = Layout::I422, .bits = 12, .alpha = true, .redFirst = false},
        {.name = "I444", .layout = Layout::I444, .bits = 8, .alpha = false, .redFirst = false},
        {.name = "I444P10", .layout = Layout::I444, .bits = 10, .alpha = false, .redFirst = false},
        {.name = "I444P12", .layout = Layout::I444, .bits = 12, .alpha = false, .redFirst = false},
        {.name = "I444A", .layout = Layout::I444, .bits = 8, .alpha = true, .redFirst = false},
        {.name = "I444AP10", .layout = Layout::I444, .bits = 10, .alpha = true, .redFirst = false},
        {.name = "I444AP12", .layout = Layout::I444, .bits = 12, .alpha = true, .redFirst = false},
        {.name = "NV12", .layout = Layout::NV12, .bits = 8, .alpha = false, .redFirst = false},
        {.name = "RGBA", .layout = Layout::RGB, .bits = 8, .alpha = true, .redFirst = true},
        {.name = "RGBX", .layout = Layout::RGB, .bits = 8, .alpha = false, .redFirst = true},
        {.name = "BGRA", .layout = Layout::RGB, .bits = 8, .alpha = true, .redFirst = false},
        {.name = "BGRX", .layout = Layout::RGB, .bits = 8, .alpha = false, .redFirst = false},
    });

    int Divide(int value, int divisor) {
      return (value + divisor - 1) / divisor;
    }

  } // namespace

  const PixelFormat &PixelFormat::Parse(const std::string &name) {
    for (const auto &format : FORMATS) {
      if (name == format.name) {
        return format;
      }
    }
    throw pybind11::value_error("Unsupported pixel format " + name);
  }

  std::vector<PixelFormat::Plane> PixelFormat::Planes() const {
    switch (layout) {
    case Layout::NV12:
      return {{.sampleBytes = 1, .subsamplingX = 1, .subsamplingY = 1},
              {.sampleBytes = 2, .subsamplingX = 2, .subsamplingY = 2}};
    case Layout::RGB:
      return {{.sampleBytes = 4, .subsamplingX = 1, .subsamplingY = 1}};
    default: {
      const int bytes = bits > kEightBit ? 2 : 1;
      const int x = layout == Layout::I444 ? 1 : 2;
      const int y = layout == Layout::I420 ? 2 : 1;
      std::vector<Plane> planes = {{.sampleBytes = bytes, .subsamplingX = 1, .subsamplingY = 1},
                                   {.sampleBytes = bytes, .subsamplingX = x, .subsamplingY = y},
                                   {.sampleBytes = bytes, .subsamplingX = x, .subsamplingY = y}};
      if (alpha) {
        planes.push_back({.sampleBytes = bytes, .subsamplingX = 1, .subsamplingY = 1});
      }
      return planes;
    }
    }
  }

  int PixelFormat::Plane::SamplesPerRow(int width) const {
    return Divide(width, subsamplingX);
  }

  int PixelFormat::Plane::Rows(int height) const {
    return Divide(height, subsamplingY);
  }

} // namespace python_webrtc
