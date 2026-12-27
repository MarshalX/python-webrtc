//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "videotoolbox.h"

#include <algorithm>
#include <atomic>
#include <memory>
#include <utility>
#include <vector>

#include <CoreMedia/CoreMedia.h>
#include <CoreVideo/CoreVideo.h>
#include <TargetConditionals.h>
#include <VideoToolbox/VideoToolbox.h>

#include <api/video/encoded_image.h>
#include <api/video/video_frame_buffer.h>
#include <api/video_codecs/h264_profile_level_id.h>
#include <common_video/h264/h264_bitstream_parser.h>
#import <components/video_codec/nalu_rewriter.h>
#include <libyuv/convert_from.h>
#include <libyuv/planar_functions.h>
#include <media/base/media_constants.h>
#include <modules/video_coding/codecs/h264/include/h264.h>
#include <modules/video_coding/codecs/interface/common_constants.h>
#include <modules/video_coding/include/video_codec_interface.h>
#include <modules/video_coding/include/video_error_codes.h>
#include <rtc_base/logging.h>

#include "pixel_buffer_planes.h"

namespace {

  using python_webrtc::PlaneData;
  using python_webrtc::PlaneStride;

  // libwebrtc: its own H.264 thresholds, which its quality scaling applies over an encoder's by default
  constexpr int kLowQpThreshold = 24;
  constexpr int kHighQpThreshold = 37;

  constexpr int kMaxKeyFrameInterval = 7200;
  constexpr int kMaxKeyFrameIntervalSeconds = 240;

  constexpr int32_t kMicrosecondsPerSecond = 1'000'000;
  constexpr int kBitsPerKilobit = 1000;

  // os: AutoLevel fits the level to the stream, the SDP's 3.1 stops at 1280x720
  CFStringRef ProfileLevelOf(const webrtc::SdpVideoFormat &format) {
    const auto id = webrtc::ParseSdpForH264ProfileLevelId(format.parameters);
    switch (id ? id->profile : webrtc::H264Profile::kProfileConstrainedBaseline) {
    case webrtc::H264Profile::kProfileConstrainedBaseline:
    case webrtc::H264Profile::kProfileBaseline:
      return kVTProfileLevel_H264_Baseline_AutoLevel;
    case webrtc::H264Profile::kProfileMain:
      return kVTProfileLevel_H264_Main_AutoLevel;
    default:
      return kVTProfileLevel_H264_High_AutoLevel;
    }
  }

  webrtc::H264PacketizationMode PacketizationModeOf(const webrtc::SdpVideoFormat &format) {
    const auto mode = format.parameters.find(static_cast<const char *>(webrtc::kH264FmtpPacketizationMode));
    const bool nonInterleaved = mode != format.parameters.end() && mode->second == "1";
    return nonInterleaved ? webrtc::H264PacketizationMode::NonInterleaved
                          : webrtc::H264PacketizationMode::SingleNalUnit;
  }

  bool IsKeyFrameRequested(const std::vector<webrtc::VideoFrameType> *types) {
    return types != nullptr && std::ranges::find(*types, webrtc::VideoFrameType::kVideoFrameKey) != types->end();
  }

  bool IsKeyFrame(CMSampleBufferRef sample) {
    CFArrayRef attachments = CMSampleBufferGetSampleAttachmentsArray(sample, /*createIfNecessary=*/0);
    if (attachments == nullptr || CFArrayGetCount(attachments) == 0) {
      return false;
    }
    const auto *const attachment = static_cast<CFDictionaryRef>(CFArrayGetValueAtIndex(attachments, 0));
    return CFDictionaryContainsKey(attachment, kCMSampleAttachmentKey_NotSync) == 0;
  }

  bool IsSoftwareEncoder(VTCompressionSessionRef session) {
#if TARGET_OS_OSX
    CFBooleanRef hardware = nullptr;
    const OSStatus status =
        VTSessionCopyProperty(session, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder, nullptr,
                              static_cast<void *>(&hardware));
    const bool software = status != noErr || hardware != kCFBooleanTrue;
    if (hardware != nullptr) {
      CFRelease(hardware);
    }
    return software;
#else
    return false;
#endif
  }

  class VideoToolboxEncoder : public webrtc::VideoEncoder {
  public:
    explicit VideoToolboxEncoder(const webrtc::SdpVideoFormat &format)
        : _profileLevel(ProfileLevelOf(format)), _packetizationMode(PacketizationModeOf(format)) {}

    ~VideoToolboxEncoder() override { DestroySession(); }

    VideoToolboxEncoder(const VideoToolboxEncoder &) = delete;
    VideoToolboxEncoder &operator=(const VideoToolboxEncoder &) = delete;
    VideoToolboxEncoder(VideoToolboxEncoder &&) = delete;
    VideoToolboxEncoder &operator=(VideoToolboxEncoder &&) = delete;

    int InitEncode(const webrtc::VideoCodec *codec, const Settings & /*settings*/) override {
      DestroySession();
      _width = codec->width;
      _height = codec->height;
      _screenshare = codec->mode == webrtc::VideoCodecMode::kScreensharing;
      _bitrate = codec->startBitrate * kBitsPerKilobit;
      _framerate = codec->maxFramerate;
      return CreateSession() ? WEBRTC_VIDEO_CODEC_OK : WEBRTC_VIDEO_CODEC_ERROR;
    }

    int32_t RegisterEncodeCompleteCallback(webrtc::EncodedImageCallback *callback) override {
      _callback = callback;
      return WEBRTC_VIDEO_CODEC_OK;
    }

    int32_t Release() override {
      DestroySession();
      return WEBRTC_VIDEO_CODEC_OK;
    }

    int32_t Encode(const webrtc::VideoFrame &frame, const std::vector<webrtc::VideoFrameType> *types) override {
      @autoreleasepool {
        if (_session == nullptr || _callback.load() == nullptr) {
          return WEBRTC_VIDEO_CODEC_UNINITIALIZED;
        }
        const bool restart = _acceptedFrameFailed.load();
        if (restart && !RestartSession()) {
          return WEBRTC_VIDEO_CODEC_FALLBACK_SOFTWARE;
        }
        const auto buffer = frame.video_frame_buffer();
        if (!RecreateSessionForNewSize(buffer->width(), buffer->height())) {
          return WEBRTC_VIDEO_CODEC_FALLBACK_SOFTWARE;
        }
        CVPixelBufferRef pixelBuffer = CreatePoolBufferWithCopyOf(*buffer);
        if (pixelBuffer == nullptr) {
          return WEBRTC_VIDEO_CODEC_ERROR;
        }

        NSDictionary *const options = restart || IsKeyFrameRequested(types)
                                          ? @{(__bridge NSString *)kVTEncodeFrameOptionKey_ForceKeyFrame : @YES}
                                          : nil;
        // os: OnEncoded, which frees it, is called for failed frames too
        auto *info = new FrameInFlight{.rtpTimestamp = frame.rtp_timestamp(),
                                       .captureTimeMs = frame.render_time_ms(),
                                       .rotation = frame.rotation(),
                                       .width = _width,
                                       .height = _height};
        const CMTime timestamp = CMTimeMake(frame.timestamp_us(), kMicrosecondsPerSecond);
        const OSStatus status = VTCompressionSessionEncodeFrame(_session, pixelBuffer, timestamp, kCMTimeInvalid,
                                                                (__bridge CFDictionaryRef)options, info, nullptr);
        CVPixelBufferRelease(pixelBuffer);

        // os: sleep invalidates the session
        const bool sessionLost = status == kVTInvalidSessionErr || status == kVTVideoEncoderMalfunctionErr;
        if (sessionLost) {
          RTC_LOG(LS_WARNING) << "VideoToolbox lost its H.264 session (" << status << "), starting a new one";
          DestroySession();
          return CreateSession() ? WEBRTC_VIDEO_CODEC_NO_OUTPUT : WEBRTC_VIDEO_CODEC_FALLBACK_SOFTWARE;
        }
        if (status != noErr) {
          return WEBRTC_VIDEO_CODEC_ERROR;
        }
        if (_holdsFramesBack) {
          VTCompressionSessionCompleteFrames(_session, timestamp);
        }
        return WEBRTC_VIDEO_CODEC_OK;
      }
    }

    void SetRates(const RateControlParameters &parameters) override {
      _bitrate = parameters.bitrate.get_sum_bps();
      _framerate = parameters.framerate_fps;
      ApplyRates();
    }

    [[nodiscard]] EncoderInfo GetEncoderInfo() const override {
      EncoderInfo info;
      info.implementation_name = "VideoToolbox";
      info.is_hardware_accelerated = true;
      info.scaling_settings = ScalingSettings(kLowQpThreshold, kHighQpThreshold);
      info.preferred_pixel_formats = {webrtc::VideoFrameBuffer::Type::kNV12, webrtc::VideoFrameBuffer::Type::kI420};
      return info;
    }

  private:
    struct FrameInFlight {
      uint32_t rtpTimestamp;
      int64_t captureTimeMs;
      webrtc::VideoRotation rotation;
      int width;
      int height;
    };

    bool CreateSession() {
      @autoreleasepool {
#if TARGET_OS_OSX
        NSDictionary *const specification =
            @{(__bridge NSString *)kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder : @YES};
#else
        NSDictionary *const specification = @{};
#endif
        NSDictionary *const poolAttributes = @{
          // NOLINTNEXTLINE(readability-redundant-parentheses): @() boxes the constant
          (__bridge NSString *)kCVPixelBufferPixelFormatTypeKey : @(kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange),
          (__bridge NSString *)kCVPixelBufferWidthKey : @(_width),
          (__bridge NSString *)kCVPixelBufferHeightKey : @(_height),
          (__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey : @{},
        };
        _acceptedFrameFailed = false;
        _sessionEncodedAFrame = false;
        const OSStatus status = VTCompressionSessionCreate(
            nullptr, _width, _height, kCMVideoCodecType_H264, (__bridge CFDictionaryRef)specification,
            (__bridge CFDictionaryRef)poolAttributes, nullptr, &OnEncoded, this, &_session);
        if (status != noErr) {
          RTC_LOG(LS_ERROR) << "VideoToolbox can't create an H.264 session: " << status;
          _session = nullptr;
          return false;
        }
        SetProperty(kVTCompressionPropertyKey_RealTime, @YES);
        SetProperty(kVTCompressionPropertyKey_ProfileLevel, (__bridge NSString *)_profileLevel);
        SetProperty(kVTCompressionPropertyKey_AllowFrameReordering, @NO);
        // NOLINTNEXTLINE(readability-redundant-parentheses): @() boxes the constant
        SetProperty(kVTCompressionPropertyKey_MaxKeyFrameInterval, @(kMaxKeyFrameInterval));
        // NOLINTNEXTLINE(readability-redundant-parentheses): @() boxes the constant
        SetProperty(kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration, @(kMaxKeyFrameIntervalSeconds));
        ApplyRates();
        _holdsFramesBack = IsSoftwareEncoder(_session);
        return true;
      }
    }

    void DestroySession() {
      if (_session != nullptr) {
        // os: returns once OnEncoded ran for every frame in flight
        VTCompressionSessionCompleteFrames(_session, kCMTimeInvalid);
        VTCompressionSessionInvalidate(_session);
        CFRelease(_session);
        _session = nullptr;
      }
    }

    bool RestartSession() {
      DestroySession();
      if (!_sessionEncodedAFrame.load()) {
        RTC_LOG(LS_ERROR) << "VideoToolbox can't encode this H.264 stream";
        return false;
      }
      RTC_LOG(LS_WARNING) << "VideoToolbox starts a new H.264 session";
      return CreateSession();
    }

    bool RecreateSessionForNewSize(int width, int height) {
      if (width == _width && height == _height) {
        return true;
      }
      DestroySession();
      _width = width;
      _height = height;
      return CreateSession();
    }

    // os: once DataRateLimits are set, VideoToolbox ignores any later rise of the bitrate
    void ApplyRates() {
      if (_session == nullptr) {
        return;
      }
      @autoreleasepool {
        if (_bitrate > 0) {
          SetProperty(kVTCompressionPropertyKey_AverageBitRate, @(_bitrate));
        }
        if (_framerate > 0) {
          SetProperty(kVTCompressionPropertyKey_ExpectedFrameRate, @(_framerate));
        }
      }
    }

    void SetProperty(CFStringRef key, id value) {
      const OSStatus status = VTSessionSetProperty(_session, key, (__bridge CFTypeRef)value);
      if (status != noErr) {
        RTC_LOG(LS_WARNING) << "VideoToolbox rejected " << [(__bridge NSString *)key UTF8String] << ": " << status;
      }
    }

    CVPixelBufferRef CreatePoolBufferWithCopyOf(webrtc::VideoFrameBuffer &buffer) {
      webrtc::scoped_refptr<webrtc::I420BufferInterface> i420;
      if (buffer.type() != webrtc::VideoFrameBuffer::Type::kNV12) {
        i420 = buffer.ToI420();
        if (i420 == nullptr) {
          return nullptr;
        }
      }
      CVPixelBufferPoolRef pool = VTCompressionSessionGetPixelBufferPool(_session);
      CVPixelBufferRef pixelBuffer = nullptr;
      if (pool == nullptr || CVPixelBufferPoolCreatePixelBuffer(nullptr, pool, &pixelBuffer) != kCVReturnSuccess) {
        return nullptr;
      }
      if (CVPixelBufferLockBaseAddress(pixelBuffer, 0) != kCVReturnSuccess) {
        CVPixelBufferRelease(pixelBuffer);
        return nullptr;
      }
      if (i420 == nullptr) {
        const auto *nv12 = buffer.GetNV12();
        libyuv::NV12Copy(nv12->DataY(), nv12->StrideY(), nv12->DataUV(), nv12->StrideUV(), PlaneData(pixelBuffer, 0),
                         PlaneStride(pixelBuffer, 0), PlaneData(pixelBuffer, 1), PlaneStride(pixelBuffer, 1),
                         nv12->width(), nv12->height());
      } else {
        libyuv::I420ToNV12(i420->DataY(), i420->StrideY(), i420->DataU(), i420->StrideU(), i420->DataV(),
                           i420->StrideV(), PlaneData(pixelBuffer, 0), PlaneStride(pixelBuffer, 0),
                           PlaneData(pixelBuffer, 1), PlaneStride(pixelBuffer, 1), i420->width(), i420->height());
      }
      CVPixelBufferUnlockBaseAddress(pixelBuffer, 0);
      CVBufferSetAttachment(pixelBuffer, kCVImageBufferYCbCrMatrixKey, kCVImageBufferYCbCrMatrix_ITU_R_601_4,
                            kCVAttachmentMode_ShouldPropagate);
      return pixelBuffer;
    }

    // os: called on VideoToolbox's thread, one frame at a time
    static void OnEncoded(void *encoder, void *info, OSStatus status, VTEncodeInfoFlags flags,
                          CMSampleBufferRef sample) {
      static_cast<VideoToolboxEncoder *>(encoder)->Deliver(
          std::unique_ptr<FrameInFlight>(static_cast<FrameInFlight *>(info)), status, flags, sample);
    }

    // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): mirrors VTCompressionOutputCallback
    void Deliver(std::unique_ptr<FrameInFlight> info, OSStatus status, VTEncodeInfoFlags flags,
                 CMSampleBufferRef sample) {
      if (status != noErr) {
        RTC_LOG(LS_ERROR) << "VideoToolbox failed to encode an H.264 frame: " << status;
        _acceptedFrameFailed = true;
        return;
      }
      auto *callback = _callback.load();
      if (callback == nullptr || sample == nullptr || (flags & kVTEncodeInfo_FrameDropped) != 0) {
        return;
      }
      const bool key = IsKeyFrame(sample);
      webrtc::Buffer annexB;
      if (!webrtc::H264CMSampleBufferToAnnexBBuffer(sample, key, &annexB)) {
        return;
      }
      _qpParser.ParseBitstream(annexB);

      webrtc::EncodedImage image;
      image._encodedWidth = info->width;
      image._encodedHeight = info->height;
      image._frameType = key ? webrtc::VideoFrameType::kVideoFrameKey : webrtc::VideoFrameType::kVideoFrameDelta;
      image.SetRtpTimestamp(info->rtpTimestamp);
      image.capture_time_ms_ = info->captureTimeMs;
      image.rotation_ = info->rotation;
      image.content_type_ =
          _screenshare ? webrtc::VideoContentType::SCREENSHARE : webrtc::VideoContentType::UNSPECIFIED;
      image.qp_ = _qpParser.GetLastSliceQp().value_or(-1);
      image.SetEncodedData(webrtc::EncodedImageBuffer::Create(std::move(annexB)));

      webrtc::CodecSpecificInfo codecInfo;
      codecInfo.codecType = webrtc::kVideoCodecH264;
      // NOLINTBEGIN(cppcoreguidelines-pro-type-union-access): libwebrtc's CodecSpecificInfo is a union
      codecInfo.codecSpecific.H264.packetization_mode = _packetizationMode;
      codecInfo.codecSpecific.H264.temporal_idx = webrtc::kNoTemporalIdx;
      codecInfo.codecSpecific.H264.idr_frame = key;
      // NOLINTEND(cppcoreguidelines-pro-type-union-access)
      callback->OnEncodedImage(image, &codecInfo);
      _sessionEncodedAFrame = true;
    }

    const CFStringRef _profileLevel;
    const webrtc::H264PacketizationMode _packetizationMode;
    std::atomic<webrtc::EncodedImageCallback *> _callback = nullptr;
    VTCompressionSessionRef _session = nullptr;
    int _width = 0;
    int _height = 0;
    bool _screenshare = false;
    bool _holdsFramesBack = false;
    uint32_t _bitrate = 0;
    double _framerate = 0;
    std::atomic<bool> _acceptedFrameFailed = false;
    std::atomic<bool> _sessionEncodedAFrame = false;
    webrtc::H264BitstreamParser _qpParser;
  };

} // namespace

namespace python_webrtc {

  std::vector<webrtc::SdpVideoFormat> VideoToolboxEncoderAdapter::SupportedFormats() {
    constexpr auto kLevelOfBrowsers = webrtc::H264Level::kLevel3_1;
    return {webrtc::CreateH264Format(webrtc::H264Profile::kProfileConstrainedHigh, kLevelOfBrowsers, "1"),
            // spec: the same stream when no frame is reordered, for browsers that offer no Constrained High
            webrtc::CreateH264Format(webrtc::H264Profile::kProfileHigh, kLevelOfBrowsers, "1"),
            webrtc::CreateH264Format(webrtc::H264Profile::kProfileConstrainedBaseline, kLevelOfBrowsers, "1")};
  }

  std::unique_ptr<webrtc::VideoEncoder>
  VideoToolboxEncoderAdapter::CreateEncoder(const webrtc::Environment & /*env*/, const webrtc::SdpVideoFormat &format) {
    return std::make_unique<VideoToolboxEncoder>(format);
  }

  bool VideoToolboxEncoderAdapter::IsScalabilityModeSupported(webrtc::ScalabilityMode mode) {
    return mode == webrtc::ScalabilityMode::kL1T1;
  }

} // namespace python_webrtc
