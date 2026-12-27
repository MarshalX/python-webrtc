//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_VIDEO_FRAME_BUFFER_H_
#define PYTHON_WEBRTC_MEDIA_VIDEO_FRAME_BUFFER_H_

#include <array>
#include <cstdint>
#include <memory>
#include <string>
#include <tuple>
#include <vector>

#include <api/scoped_refptr.h>
#include <api/video/video_frame_buffer.h>

#include <pybind11/pybind11.h>

#include "../utils/native_object.h"
#include "pixel_format.h"

namespace python_webrtc {

  class VideoFrameBuffer : public NativeObject<VideoFrameBuffer> {
  public:
    static constexpr const char *kName = "VideoFrameBuffer";

    using OffsetAndStride = std::tuple<size_t, size_t>;
    using PlaneCopy = std::tuple<size_t, size_t, size_t, size_t, size_t, size_t>;

    static void Init(pybind11::module &m);

    static std::shared_ptr<VideoFrameBuffer> FromWebrtc(webrtc::scoped_refptr<webrtc::VideoFrameBuffer> buffer);

    static std::shared_ptr<VideoFrameBuffer> FromData(const std::string &format, int width, int height,
                                                      const pybind11::buffer &data,
                                                      const std::vector<OffsetAndStride> &layout);

    [[nodiscard]] std::string GetFormat() const { return _format->name; }

    [[nodiscard]] int width() const { return _width; }

    [[nodiscard]] int height() const { return _height; }

    [[nodiscard]] std::shared_ptr<VideoFrameBuffer> WithoutAlpha() const;

    void CopyPlanes(const pybind11::buffer &destination, const std::vector<PlaneCopy> &copies) const;

    struct Rect {
      int x;
      int y;
      int width;
      int height;
    };

    struct Rows {
      size_t offset;
      size_t stride;
    };

    struct YuvColors {
      std::string matrix;
      bool fullRange;
    };

    void ConvertTo(const pybind11::buffer &destination, const std::string &format, const Rect &rect, const Rows &rows,
                   const YuvColors &colors) const;

    struct Planes {
      std::array<const uint8_t *, 4> data;
      std::array<int, 4> stride;
    };

    [[nodiscard]] webrtc::scoped_refptr<webrtc::VideoFrameBuffer> ToWebrtc() const;

  private:
    friend class NativeObject<VideoFrameBuffer>;

    VideoFrameBuffer(const PixelFormat &format, int width, int height)
        : _format(&format), _width(width), _height(height) {}

    VideoFrameBuffer(const VideoFrameBuffer &other, const PixelFormat &format)
        : _format(&format), _width(other._width), _height(other._height), _data(other._data),
          _strideBytes(other._strideBytes), _keptBuffer(other._keptBuffer), _keptBytes(other._keptBytes) {}

    struct EightBit {
      std::array<const uint8_t *, 4> data{};
      std::array<int, 4> stride{};
      std::vector<uint8_t> storage;
    };

    [[nodiscard]] EightBit ToEightBit() const;

    [[nodiscard]] Planes PlanesFrom(const EightBit &source, int x, int y) const;

    [[nodiscard]] bool Contains(const Rect &rect) const;

    const PixelFormat *_format;
    int _width;
    int _height;
    std::array<const uint8_t *, 4> _data{};
    std::array<int, 4> _strideBytes{};
    webrtc::scoped_refptr<webrtc::VideoFrameBuffer> _keptBuffer;
    std::shared_ptr<std::vector<uint8_t>> _keptBytes;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_VIDEO_FRAME_BUFFER_H_
