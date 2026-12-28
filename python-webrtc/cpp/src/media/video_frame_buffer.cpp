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
#include <cstring>
#include <limits>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <pybind11/stl.h>

#include "../utils/buffer.h"
#include "../utils/fork.h"
#include "../utils/gil.h"
#include "frame_buffer_pool.h"
#include "pixel_format.h"

namespace python_webrtc {

  namespace {

    constexpr int kMaxSampleBytes = 4;
    constexpr int kMaxDimension = 1 << 24;
    static_assert(kMaxDimension <= std::numeric_limits<int>::max() / kMaxSampleBytes);

    using Layout = PixelFormat::Layout;

    void CopyRows(const uint8_t *source, size_t sourceStride, uint8_t *target, size_t targetStride, size_t rowBytes,
                  size_t rows) {
      if (sourceStride == rowBytes && targetStride == rowBytes) {
        std::memcpy(target, source, rowBytes * rows);
        return;
      }
      for (size_t row = 0; row < rows; ++row) {
        std::memcpy(target + (row * targetStride), source + (row * sourceStride), rowBytes);
      }
    }

    struct DataFramePool : FrameBufferPool {
      static constexpr size_t kFewAsIdleOnesKeepMegabytes = 3;

      DataFramePool() : FrameBufferPool(kFewAsIdleOnesKeepMegabytes) {}
    };

    struct PooledBuffer {
      webrtc::scoped_refptr<webrtc::VideoFrameBuffer> buffer;
      std::array<uint8_t *, 4> data{};
      std::array<int, 4> stride{};
    };

    template <typename Buffer>
    PooledBuffer Planar(webrtc::scoped_refptr<Buffer> buffer) {
      PooledBuffer result{.data = {buffer->MutableDataY(), buffer->MutableDataU(), buffer->MutableDataV(), nullptr},
                          .stride = {buffer->StrideY(), buffer->StrideU(), buffer->StrideV(), 0}};
      result.buffer = std::move(buffer);
      return result;
    }

    std::optional<PooledBuffer> Pooled(const PixelFormat &format, int width, int height) {
      if (format.bits != kEightBit || format.alpha) {
        return std::nullopt;
      }
      static ForkLocal<DataFramePool> pools;
      auto &pool = pools.Get();
      switch (format.layout) {
      case Layout::I420:
        return Planar(pool.CreateI420(width, height));
      case Layout::I422:
        return Planar(pool.CreateI422(width, height));
      case Layout::I444:
        return Planar(pool.CreateI444(width, height));
      case Layout::NV12: {
        auto buffer = pool.CreateNV12(width, height);
        PooledBuffer result{.data = {buffer->MutableDataY(), buffer->MutableDataUV(), nullptr, nullptr},
                            .stride = {buffer->StrideY(), buffer->StrideUV(), 0, 0}};
        result.buffer = std::move(buffer);
        return result;
      }
      default:
        return std::nullopt;
      }
    }

  } // namespace

  void VideoFrameBuffer::Init(pybind11::module &m) {
    pybind11::class_<VideoFrameBuffer, std::shared_ptr<VideoFrameBuffer>>(m, "VideoFrameBuffer")
        .def_property_readonly("_id", &VideoFrameBuffer::Id)
        .def_static("fromData", &VideoFrameBuffer::FromData, pybind11::arg("format"), pybind11::arg("width"),
                    pybind11::arg("height"), pybind11::arg("data"), pybind11::arg("layout"))
        .def_property_readonly("format", &VideoFrameBuffer::GetFormat)
        .def_property_readonly("width", &VideoFrameBuffer::width)
        .def_property_readonly("height", &VideoFrameBuffer::height)
        .def("withoutAlpha", &VideoFrameBuffer::WithoutAlpha)
        .def("copyPlanes", &VideoFrameBuffer::CopyPlanes, pybind11::arg("destination"), pybind11::arg("planes"))
        .def(
            "convertTo",
            [](const VideoFrameBuffer &self, const pybind11::buffer &destination, const std::string &format, int x,
               int y, int width, int height, size_t offset, size_t stride, const std::string &matrix, bool fullRange) {
              self.ConvertTo(destination, format, {.x = x, .y = y, .width = width, .height = height},
                             {.offset = offset, .stride = stride}, {.matrix = matrix, .fullRange = fullRange});
            },
            pybind11::arg("destination"), pybind11::arg("format"), pybind11::arg("x"), pybind11::arg("y"),
            pybind11::arg("width"), pybind11::arg("height"), pybind11::arg("offset"), pybind11::arg("stride"),
            pybind11::arg("matrix"), pybind11::arg("fullRange"));
  }

  std::shared_ptr<VideoFrameBuffer>
  VideoFrameBuffer::FromWebrtc(webrtc::scoped_refptr<webrtc::VideoFrameBuffer> buffer) {
    using Type = webrtc::VideoFrameBuffer::Type;
    std::shared_ptr<VideoFrameBuffer> result;
    auto wrapYuv = [&](const char *name, const webrtc::PlanarYuv8Buffer *planes) {
      result = Create(PixelFormat::Parse(name), buffer->width(), buffer->height());
      result->_data = {planes->DataY(), planes->DataU(), planes->DataV(), nullptr};
      result->_strideBytes = {planes->StrideY(), planes->StrideU(), planes->StrideV(), 0};
    };
    switch (buffer->type()) {
    case Type::kI420A: {
      const auto *planes = buffer->GetI420A();
      wrapYuv("I420A", planes);
      result->_data[3] = planes->DataA();
      result->_strideBytes[3] = planes->StrideA();
      break;
    }
    case Type::kI422:
      wrapYuv("I422", buffer->GetI422());
      break;
    case Type::kI444:
      wrapYuv("I444", buffer->GetI444());
      break;
    case Type::kNV12: {
      const auto *planes = buffer->GetNV12();
      result = Create(PixelFormat::Parse("NV12"), buffer->width(), buffer->height());
      result->_data = {planes->DataY(), planes->DataUV(), nullptr, nullptr};
      result->_strideBytes = {planes->StrideY(), planes->StrideUV(), 0, 0};
      break;
    }
    default:
      if (buffer->type() != Type::kI420) {
        buffer = buffer->ToI420();
        if (!buffer) {
          throw std::runtime_error("The frame can't be converted to I420");
        }
      }
      wrapYuv("I420", buffer->GetI420());
      break;
    }
    result->_keptBuffer = std::move(buffer);
    return result;
  }

  // NOLINTNEXTLINE(readability-function-size): one pass over the planes of every frame
  std::shared_ptr<VideoFrameBuffer> VideoFrameBuffer::FromData(const std::string &formatName, int width, int height,
                                                               const pybind11::buffer &data,
                                                               const std::vector<OffsetAndStride> &layout) {
    const auto &format = PixelFormat::Parse(formatName);
    auto planes = format.Planes();
    if (width <= 0 || height <= 0 || width > kMaxDimension || height > kMaxDimension) {
      throw pybind11::value_error("The frame must have a positive size of at most " + std::to_string(kMaxDimension));
    }
    if (layout.size() != planes.size()) {
      throw pybind11::value_error("The layout must have one entry per plane");
    }

    auto info = ContiguousBuffer(data);
    const auto *source = static_cast<const uint8_t *>(info.ptr);
    auto sourceSize = static_cast<size_t>(info.size * info.itemsize);

    auto result = Create(format, width, height);
    std::array<size_t, 4> offsets{};
    std::array<size_t, 4> rows{};
    size_t total = 0;
    for (size_t i = 0; i < planes.size(); ++i) {
      offsets[i] = total;
      result->_strideBytes[i] = planes[i].SamplesPerRow(width) * planes[i].sampleBytes;
      rows[i] = planes[i].Rows(height);
      auto [offset, stride] = layout[i];
      if (std::cmp_less(stride, result->_strideBytes[i]) ||
          !RowsFit(offset, stride, rows[i], result->_strideBytes[i], sourceSize)) {
        throw pybind11::value_error("The layout doesn't fit in the data");
      }
      total += static_cast<size_t>(result->_strideBytes[i]) * rows[i];
    }
    {
      const gil_release release;
      if (auto pooled = Pooled(format, width, height)) {
        for (size_t i = 0; i < planes.size(); ++i) {
          auto [offset, stride] = layout[i];
          CopyRows(source + offset, stride, pooled->data[i], pooled->stride[i], result->_strideBytes[i], rows[i]);
          result->_data[i] = pooled->data[i];
        }
        result->_strideBytes = pooled->stride;
        result->_keptBuffer = std::move(pooled->buffer);
        return result;
      }
      result->_keptBytes = std::make_shared<std::vector<uint8_t>>(total);
      for (size_t i = 0; i < planes.size(); ++i) {
        auto [offset, stride] = layout[i];
        CopyRows(source + offset, stride, result->_keptBytes->data() + offsets[i], result->_strideBytes[i],
                 result->_strideBytes[i], rows[i]);
        result->_data[i] = result->_keptBytes->data() + offsets[i];
      }
    }
    return result;
  }

  std::shared_ptr<VideoFrameBuffer> VideoFrameBuffer::WithoutAlpha() const {
    if (!_format->alpha) {
      throw pybind11::value_error("The frame has no alpha");
    }
    std::string name = _format->name;
    if (_format->layout == Layout::RGB) {
      name.back() = 'X';
    } else {
      name.erase(name.find('A'), 1);
    }
    auto result = Create(*this, PixelFormat::Parse(name));
    if (_format->layout != Layout::RGB) {
      result->_data[3] = nullptr;
      result->_strideBytes[3] = 0;
    }
    return result;
  }

  void VideoFrameBuffer::CopyPlanes(const pybind11::buffer &destination, const std::vector<PlaneCopy> &copies) const {
    auto info = ContiguousBuffer(destination, true);
    auto size = static_cast<size_t>(info.size * info.itemsize);
    auto *target = static_cast<uint8_t *>(info.ptr);
    auto planes = _format->Planes();
    if (copies.size() != planes.size()) {
      throw pybind11::value_error("One copy per plane is needed");
    }
    for (size_t i = 0; i < planes.size(); ++i) {
      auto [leftBytes, top, rowBytes, rows, offset, stride] = copies[i];
      const size_t planeRows = planes[i].Rows(_height);
      const size_t planeRowBytes = static_cast<size_t>(planes[i].SamplesPerRow(_width)) * planes[i].sampleBytes;
      if (rows > 0 && rowBytes > 0 &&
          (top > planeRows || rows > planeRows - top || leftBytes > planeRowBytes ||
           rowBytes > planeRowBytes - leftBytes || stride < rowBytes ||
           !RowsFit(offset, stride, rows, rowBytes, size))) {
        throw pybind11::value_error("The copy is out of the bounds of the frame or of the destination");
      }
    }

    const gil_release release;
    for (size_t i = 0; i < planes.size(); ++i) {
      auto [leftBytes, top, rowBytes, rows, offset, stride] = copies[i];
      for (size_t row = 0; row < rows && rowBytes > 0; ++row) {
        std::memcpy(target + offset + (row * stride), _data[i] + ((top + row) * _strideBytes[i]) + leftBytes, rowBytes);
      }
    }
  }

} // namespace python_webrtc
