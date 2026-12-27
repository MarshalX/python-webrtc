//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "video_frame_buffer.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>

#include <api/video/i420_buffer.h>
#include <common_video/include/video_frame_buffer.h>
#include <libyuv/convert.h>
#include <libyuv/convert_argb.h>
#include <libyuv/convert_from_argb.h>
#include <libyuv/planar_functions.h>

#include "../utils/buffer.h"
#include "../utils/gil.h"
#include "pixel_format.h"

namespace python_webrtc {

  namespace {

    constexpr uint8_t kOpaque = 255;

    using Layout = PixelFormat::Layout;

    // libwebrtc: libyuv's ARGB is B, G, R, A in memory, swapping U and V (Yvu) swaps R and B
    // NOLINTNEXTLINE(readability-function-cognitive-complexity): a table of libyuv's constants
    const libyuv::YuvConstants *YuvMatrix(const std::string &matrix, bool fullRange, bool swapped) {
      if (matrix == "bt709") {
        if (swapped) {
          return fullRange ? &libyuv::kYvuF709Constants : &libyuv::kYvuH709Constants;
        }
        return fullRange ? &libyuv::kYuvF709Constants : &libyuv::kYuvH709Constants;
      }
      if (matrix == "bt2020-ncl") {
        if (swapped) {
          return fullRange ? &libyuv::kYvuV2020Constants : &libyuv::kYvu2020Constants;
        }
        return fullRange ? &libyuv::kYuvV2020Constants : &libyuv::kYuv2020Constants;
      }
      if (swapped) {
        return fullRange ? &libyuv::kYvuJPEGConstants : &libyuv::kYvuI601Constants;
      }
      return fullRange ? &libyuv::kYuvJPEGConstants : &libyuv::kYuvI601Constants;
    }

    auto AlphaToArgb(Layout layout) {
      switch (layout) {
      case Layout::I420:
        return libyuv::I420AlphaToARGBMatrix;
      case Layout::I422:
        return libyuv::I422AlphaToARGBMatrix;
      default:
        return libyuv::I444AlphaToARGBMatrix;
      }
    }

    auto ToArgb(Layout layout) {
      switch (layout) {
      case Layout::I420:
        return libyuv::I420ToARGBMatrix;
      case Layout::I422:
        return libyuv::I422ToARGBMatrix;
      default:
        return libyuv::I444ToARGBMatrix;
      }
    }

    auto ToI420(Layout layout) {
      switch (layout) {
      case Layout::I420:
        return libyuv::I420Copy;
      case Layout::I422:
        return libyuv::I422ToI420;
      default:
        return libyuv::I444ToI420;
      }
    }

    struct RgbImage {
      uint8_t *data;
      int stride;
      int width;
      int height;
      bool redFirst;
    };

    void FillOpaque(const RgbImage &image) {
      for (int row = 0; row < image.height; ++row) {
        auto *pixel = image.data + (static_cast<std::ptrdiff_t>(row) * image.stride) + 3;
        for (int column = 0; column < image.width; ++column, pixel += 4) {
          *pixel = kOpaque;
        }
      }
    }

    using Planes = VideoFrameBuffer::Planes;

    struct ChromaPlanes {
      explicit ChromaPlanes(bool swapped) : u(swapped ? 2 : 1), v(swapped ? 1 : 2) {}

      int u;
      int v;
    };

    bool ConvertYuv(Layout layout, const Planes &planes, const libyuv::YuvConstants *constants, const RgbImage &image) {
      const auto &[data, stride] = planes;
      const ChromaPlanes chroma(image.redFirst);
      return ToArgb(layout)(data[0], stride[0], data[chroma.u], stride[chroma.u], data[chroma.v], stride[chroma.v],
                            image.data, image.stride, constants, image.width, image.height) == 0;
    }

    bool ConvertYuvWithAlpha(Layout layout, const Planes &planes, const libyuv::YuvConstants *constants,
                             const RgbImage &image) {
      const auto &[data, stride] = planes;
      const ChromaPlanes chroma(image.redFirst);
      return AlphaToArgb(layout)(data[0], stride[0], data[chroma.u], stride[chroma.u], data[chroma.v], stride[chroma.v],
                                 data[3], stride[3], image.data, image.stride, constants, image.width, image.height,
                                 0) == 0;
    }

    bool ConvertNv12(const Planes &planes, const libyuv::YuvConstants *constants, const RgbImage &image) {
      const auto &[data, stride] = planes;
      auto convert = image.redFirst ? libyuv::NV21ToARGBMatrix : libyuv::NV12ToARGBMatrix;
      return convert(data[0], stride[0], data[1], stride[1], image.data, image.stride, constants, image.width,
                     image.height) == 0;
    }

    bool ConvertRgb(const Planes &planes, bool redFirst, const RgbImage &image) {
      auto convert = redFirst == image.redFirst ? libyuv::ARGBCopy : libyuv::ARGBToABGR;
      return convert(planes.data[0], planes.stride[0], image.data, image.stride, image.width, image.height) == 0;
    }

  } // namespace

  VideoFrameBuffer::EightBit VideoFrameBuffer::ToEightBit() const {
    EightBit result;
    if (_format->bits == kEightBit) {
      result.data = _data;
      result.stride = _strideBytes;
      return result;
    }
    auto planes = _format->Planes();
    std::array<size_t, 4> offsets{};
    size_t total = 0;
    for (size_t i = 0; i < planes.size(); ++i) {
      offsets[i] = total;
      result.stride[i] = planes[i].SamplesPerRow(_width);
      total += static_cast<size_t>(result.stride[i]) * planes[i].Rows(_height);
    }
    result.storage.resize(total);
    const int scaleToEightBits = 1 << (16 + kEightBit - _format->bits);
    for (size_t i = 0; i < planes.size(); ++i) {
      auto *target = result.storage.data() + offsets[i];
      // NOLINTNEXTLINE(cppcoreguidelines-pro-type-reinterpret-cast): deeper samples are 16-bit, stored as bytes
      libyuv::Convert16To8Plane(reinterpret_cast<const uint16_t *>(_data[i]), _strideBytes[i] / 2, target,
                                result.stride[i], scaleToEightBits, result.stride[i], planes[i].Rows(_height));
      result.data[i] = target;
    }
    return result;
  }

  VideoFrameBuffer::Planes VideoFrameBuffer::PlanesFrom(const EightBit &source, int x, int y) const {
    Planes planes{.data = {}, .stride = source.stride};
    const auto formats = _format->Planes();
    const bool shiftedToEightBits = _format->bits != kEightBit;
    for (size_t i = 0; i < formats.size(); ++i) {
      const auto &format = formats[i];
      const int sampleBytes = shiftedToEightBits ? 1 : format.sampleBytes;
      planes.data[i] = source.data[i] + (static_cast<std::ptrdiff_t>(y / format.subsamplingY) * source.stride[i]) +
                       (static_cast<std::ptrdiff_t>(x / format.subsamplingX) * sampleBytes);
    }
    return planes;
  }

  void VideoFrameBuffer::ConvertTo(const pybind11::buffer &destination, const std::string &formatName, const Rect &rect,
                                   const Rows &rows, const YuvColors &colors) const {
    const auto &format = PixelFormat::Parse(formatName);
    if (format.layout != Layout::RGB) {
      throw pybind11::value_error("Frames are converted to RGB formats only");
    }
    if (!Contains(rect)) {
      throw pybind11::value_error("The rect is out of the bounds of the frame");
    }
    auto info = ContiguousBuffer(destination, true);
    const auto rowBytes = static_cast<size_t>(rect.width) * 4;
    const auto size = static_cast<size_t>(info.size * info.itemsize);
    if (rows.stride < rowBytes || !RowsFit(rows.offset, rows.stride, rect.height, rowBytes, size)) {
      throw pybind11::value_error("The destination is too small");
    }
    const RgbImage image{
        .data = static_cast<uint8_t *>(info.ptr) + rows.offset,
        .stride = static_cast<int>(rows.stride),
        .width = rect.width,
        .height = rect.height,
        .redFirst = format.redFirst,
    };
    const bool keepsAlpha = format.alpha && _format->alpha;
    const auto *constants = YuvMatrix(colors.matrix, colors.fullRange, format.redFirst);

    const gil_release release;
    const auto source = ToEightBit();
    const auto planes = PlanesFrom(source, rect.x, rect.y);
    bool converted = false;
    switch (_format->layout) {
    case Layout::RGB:
      converted = ConvertRgb(planes, _format->redFirst, image);
      break;
    case Layout::NV12:
      converted = ConvertNv12(planes, constants, image);
      break;
    default:
      converted = keepsAlpha ? ConvertYuvWithAlpha(_format->layout, planes, constants, image)
                             : ConvertYuv(_format->layout, planes, constants, image);
      break;
    }
    if (!converted) {
      throw std::runtime_error("The frame can't be converted");
    }
    if (!keepsAlpha) {
      FillOpaque(image);
    }
  }

  bool VideoFrameBuffer::Contains(const Rect &rect) const {
    return rect.x >= 0 && rect.y >= 0 && rect.width > 0 && rect.height > 0 && rect.x <= _width - rect.width &&
           rect.y <= _height - rect.height;
  }

  // NOLINTNEXTLINE(readability-function-cognitive-complexity): a case per layout
  webrtc::scoped_refptr<webrtc::VideoFrameBuffer> VideoFrameBuffer::ToWebrtc() const {
    const auto &format = *_format;
    // libwebrtc: an I420A buffer can't be passed on without its alpha, so its planes are wrapped again
    const bool alphaDropped =
        !format.alpha && _keptBuffer && _keptBuffer->type() == webrtc::VideoFrameBuffer::Type::kI420A;
    if (_keptBuffer && !alphaDropped) {
      return _keptBuffer;
    }
    auto keepPlanesAlive = [owned = _keptBytes, webrtc = _keptBuffer]() {};
    if (format.layout == Layout::RGB) {
      auto buffer = webrtc::I420Buffer::Create(_width, _height);
      auto convert = format.redFirst ? libyuv::ABGRToI420 : libyuv::ARGBToI420;
      convert(_data[0], _strideBytes[0], buffer->MutableDataY(), buffer->StrideY(), buffer->MutableDataU(),
              buffer->StrideU(), buffer->MutableDataV(), buffer->StrideV(), _width, _height);
      return buffer;
    }
    if (format.bits == kEightBit) {
      switch (format.layout) {
      case Layout::I420:
        if (format.alpha) {
          return webrtc::WrapI420ABuffer(_width, _height, _data[0], _strideBytes[0], _data[1], _strideBytes[1],
                                         _data[2], _strideBytes[2], _data[3], _strideBytes[3], keepPlanesAlive);
        }
        return webrtc::WrapI420Buffer(_width, _height, _data[0], _strideBytes[0], _data[1], _strideBytes[1], _data[2],
                                      _strideBytes[2], keepPlanesAlive);
      case Layout::I422:
        if (!format.alpha) {
          return webrtc::WrapI422Buffer(_width, _height, _data[0], _strideBytes[0], _data[1], _strideBytes[1], _data[2],
                                        _strideBytes[2], keepPlanesAlive);
        }
        break;
      default:
        if (!format.alpha) {
          return webrtc::WrapI444Buffer(_width, _height, _data[0], _strideBytes[0], _data[1], _strideBytes[1], _data[2],
                                        _strideBytes[2], keepPlanesAlive);
        }
        break;
      }
    }
    auto eightBitWithoutAlpha = webrtc::I420Buffer::Create(_width, _height);
    auto source = ToEightBit();
    ToI420(format.layout)(source.data[0], source.stride[0], source.data[1], source.stride[1], source.data[2],
                          source.stride[2], eightBitWithoutAlpha->MutableDataY(), eightBitWithoutAlpha->StrideY(),
                          eightBitWithoutAlpha->MutableDataU(), eightBitWithoutAlpha->StrideU(),
                          eightBitWithoutAlpha->MutableDataV(), eightBitWithoutAlpha->StrideV(), _width, _height);
    return eightBitWithoutAlpha;
  }

} // namespace python_webrtc
