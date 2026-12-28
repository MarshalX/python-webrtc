//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "videotoolbox.h"

#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <utility>
#include <vector>

#include <CoreVideo/CoreVideo.h>

#include <api/video/encoded_image.h>
#include <api/video/i420_buffer.h>
#include <api/video/video_frame_buffer.h>
#include <api/video_codecs/h264_profile_level_id.h>
#include <api/video_codecs/video_decoder_software_fallback_wrapper.h>
#import <components/video_codec/RTCVideoDecoderFactoryH264.h>
#import <components/video_frame_buffer/RTCCVPixelBuffer.h>
#include <modules/video_coding/codecs/h264/include/h264.h>
#include <modules/video_coding/include/video_error_codes.h>
#include <native/api/video_decoder_factory.h>
#include <native/src/objc_frame_buffer.h>

#include "../media/frame_buffer_pool.h"
#include "openh264.h"
#include "pixel_buffer_planes.h"

namespace {

  using python_webrtc::PlaneData;
  using python_webrtc::PlaneStride;

  // spec: video range is 16-235 for luma and 16-240 for chroma
  constexpr unsigned kVideoRangeOffset = 16;
  constexpr unsigned kLumaRange = 219;
  constexpr unsigned kChromaRange = 224;
  constexpr unsigned kFullRange = 255;
  constexpr unsigned kByteBits = 8;

  CVPixelBufferRef PixelBufferOf(webrtc::VideoFrameBuffer &buffer) {
    const auto *objc = dynamic_cast<const webrtc::ObjCFrameBuffer *>(&buffer);
    if (objc == nullptr) {
      return nullptr;
    }
    const id wrapped = objc->wrapped_frame_buffer();
    return [wrapped isKindOfClass:[RTC_OBJC_TYPE(RTCCVPixelBuffer) class]]
               ? static_cast<RTC_OBJC_TYPE(RTCCVPixelBuffer) *>(wrapped).pixelBuffer
               : nullptr;
  }

  class VideoRangeDecoder : public webrtc::VideoDecoder, public webrtc::DecodedImageCallback {
  public:
    explicit VideoRangeDecoder(std::unique_ptr<webrtc::VideoDecoder> decoder) : _decoder(std::move(decoder)) {}

    bool Configure(const Settings &settings) override {
      _pool.Resize(settings.buffer_pool_size());
      return _decoder->Configure(settings);
    }

    int32_t Decode(const webrtc::EncodedImage &image, int64_t renderTimeMs) override {
      return _decoder->Decode(image, renderTimeMs);
    }

    int32_t RegisterDecodeCompleteCallback(webrtc::DecodedImageCallback *callback) override {
      _callback = callback;
      return _decoder->RegisterDecodeCompleteCallback(callback != nullptr ? this : nullptr);
    }

    int32_t Release() override { return _decoder->Release(); }

    DecoderInfo GetDecoderInfo() const override { return _decoder->GetDecoderInfo(); }

    const char *ImplementationName() const override { return _decoder->ImplementationName(); }

    int32_t Decoded(webrtc::VideoFrame &frame) override {
      auto *callback = _callback.load();
      return callback != nullptr && EnsureVideoRange(frame) ? callback->Decoded(frame) : WEBRTC_VIDEO_CODEC_ERROR;
    }

    int32_t Decoded(webrtc::VideoFrame &frame, int64_t decodeTimeMs) override {
      auto *callback = _callback.load();
      return callback != nullptr && EnsureVideoRange(frame) ? callback->Decoded(frame, decodeTimeMs)
                                                            : WEBRTC_VIDEO_CODEC_ERROR;
    }

    void Decoded(webrtc::VideoFrame &frame, std::optional<int32_t> decodeTimeMs,
                 std::optional<uint8_t> quantizer) override {
      auto *callback = _callback.load();
      if (callback != nullptr && EnsureVideoRange(frame)) {
        callback->Decoded(frame, decodeTimeMs, quantizer);
      }
    }

  private:
    bool EnsureVideoRange(webrtc::VideoFrame &frame) {
      CVPixelBufferRef pixelBuffer = PixelBufferOf(*frame.video_frame_buffer());
      if (pixelBuffer == nullptr ||
          CVPixelBufferGetPixelFormatType(pixelBuffer) != kCVPixelFormatType_420YpCbCr8BiPlanarFullRange) {
        return true;
      }
      if (CVPixelBufferLockBaseAddress(pixelBuffer, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {
        return false;
      }
      const int width = static_cast<int>(CVPixelBufferGetWidth(pixelBuffer));
      const int height = static_cast<int>(CVPixelBufferGetHeight(pixelBuffer));
      const uint8_t *luma = PlaneData(pixelBuffer, 0);
      const uint8_t *chroma = PlaneData(pixelBuffer, 1);
      if (luma == nullptr || chroma == nullptr) {
        CVPixelBufferUnlockBaseAddress(pixelBuffer, kCVPixelBufferLock_ReadOnly);
        return false;
      }
      auto i420 = _pool.CreateI420(width, height);
      ToVideoRange(luma, PlaneStride(pixelBuffer, 0), chroma, PlaneStride(pixelBuffer, 1), *i420);
      CVPixelBufferUnlockBaseAddress(pixelBuffer, kCVPixelBufferLock_ReadOnly);
      frame.set_video_frame_buffer(i420);
      return true;
    }

    static uint16_t VectorizableDivisionByFullRange(uint16_t value) {
      constexpr unsigned kExactBelow = 65280;
      static_assert((kFullRange * std::max(kLumaRange, kChromaRange)) + (kFullRange / 2) < kExactBelow);
      return static_cast<uint16_t>((value + 1 + (value >> kByteBits)) >> kByteBits);
    }

    static uint8_t Compressed(unsigned value, unsigned range) {
      const auto roundedProduct = static_cast<uint16_t>((value * range) + (kFullRange / 2));
      return static_cast<uint8_t>(kVideoRangeOffset + VectorizableDivisionByFullRange(roundedProduct));
    }

    static void ToVideoRange(const uint8_t *y, int strideY, const uint8_t *uv, int strideUV, webrtc::I420Buffer &i420) {
      // libwebrtc: the getters are virtual, a loop calling them wouldn't vectorize
      const ptrdiff_t width = i420.width();
      const ptrdiff_t height = i420.height();
      const ptrdiff_t chromaWidth = i420.ChromaWidth();
      const ptrdiff_t chromaHeight = i420.ChromaHeight();
      uint8_t *toY = i420.MutableDataY();
      uint8_t *toU = i420.MutableDataU();
      uint8_t *toV = i420.MutableDataV();
      const ptrdiff_t strideToY = i420.StrideY();
      const ptrdiff_t strideToU = i420.StrideU();
      const ptrdiff_t strideToV = i420.StrideV();
      for (ptrdiff_t row = 0; row < height; ++row) {
        const uint8_t *from = y + (row * strideY);
        uint8_t *line = toY + (row * strideToY);
        for (ptrdiff_t column = 0; column < width; ++column) {
          line[column] = Compressed(from[column], kLumaRange);
        }
      }
      for (ptrdiff_t row = 0; row < chromaHeight; ++row) {
        const uint8_t *from = uv + (row * strideUV);
        uint8_t *u = toU + (row * strideToU);
        uint8_t *v = toV + (row * strideToV);
        for (ptrdiff_t column = 0; column < chromaWidth; ++column) {
          u[column] = Compressed(from[2 * column], kChromaRange);
          v[column] = Compressed(from[(2 * column) + 1], kChromaRange);
        }
      }
    }

    std::unique_ptr<webrtc::VideoDecoder> _decoder;
    // os: VideoToolbox calls back on a thread of its own
    std::atomic<webrtc::DecodedImageCallback *> _callback = nullptr;
    python_webrtc::FrameBufferPool _pool;
  };

  webrtc::VideoDecoderFactory &LeakedDecoderFactory() {
    static auto *factory =
        webrtc::ObjCToNativeVideoDecoderFactory([[RTC_OBJC_TYPE(RTCVideoDecoderFactoryH264) alloc] init]).release();
    return *factory;
  }

} // namespace

namespace python_webrtc {

  std::vector<webrtc::SdpVideoFormat> VideoToolboxDecoderAdapter::SupportedFormats() {
    // libwebrtc: its own factory lists only Constrained Baseline and Constrained High
    std::vector<webrtc::SdpVideoFormat> formats;
    for (const auto profile : {webrtc::H264Profile::kProfileConstrainedBaseline, webrtc::H264Profile::kProfileBaseline,
                               webrtc::H264Profile::kProfileMain, webrtc::H264Profile::kProfileConstrainedHigh,
                               webrtc::H264Profile::kProfileHigh}) {
      for (const auto *mode : {"1", "0"}) {
        formats.push_back(webrtc::CreateH264Format(profile, webrtc::H264Level::kLevel3_1, mode));
      }
    }
    return formats;
  }

  std::unique_ptr<webrtc::VideoDecoder>
  VideoToolboxDecoderAdapter::CreateDecoder(const webrtc::Environment &env, const webrtc::SdpVideoFormat &format) {
    auto decoder = LeakedDecoderFactory().Create(env, format);
    if (decoder == nullptr) {
      return nullptr;
    }
    std::unique_ptr<webrtc::VideoDecoder> videoToolbox = std::make_unique<VideoRangeDecoder>(std::move(decoder));
    auto fallback = OpenH264::Enabled() ? OpenH264DecoderAdapter::CreateDecoder(env, format) : nullptr;
    if (fallback == nullptr) {
      return videoToolbox;
    }
    return webrtc::CreateVideoDecoderSoftwareFallbackWrapper(env, std::move(fallback), std::move(videoToolbox));
  }

} // namespace python_webrtc
