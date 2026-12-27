//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_video_track_source.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <limits>

#include <api/video/i420_buffer.h>
#include <rtc_base/time_utils.h>

#include "../media/frame_adaptation.h"
#include "../media/local_video_sink.h"

namespace python_webrtc {

  namespace {

    constexpr int kMaxEncodableSide = std::numeric_limits<uint16_t>::max();
    constexpr int kMaxVp8Side = 16383;
    constexpr int kMinEncodableSide = 2;
    constexpr int kFramesEncodersDropAtNewSize = 4;
    constexpr int kPromptBlackFrames = (2 * kFramesEncodersDropAtNewSize) + 1;
    constexpr int64_t kBlackIntervalMs = 1000;

    int LongestSide(const webrtc::VideoFrame &frame) {
      return std::max(frame.width(), frame.height());
    }

    bool IsEncodableSize(const webrtc::VideoFrame &frame) {
      return LongestSide(frame) <= kMaxEncodableSide;
    }

    webrtc::VideoFrame WithSizeAnyEncoderTakes(const webrtc::VideoFrame &frame) {
      if (LongestSide(frame) <= kMaxVp8Side) {
        return frame;
      }
      const int divisor = (LongestSide(frame) / kMaxVp8Side) + 1;
      webrtc::VideoFrame shape = frame;
      shape.set_video_frame_buffer(webrtc::I420Buffer::Create(std::max(kMinEncodableSide, frame.width() / divisor),
                                                              std::max(kMinEncodableSide, frame.height() / divisor)));
      shape.clear_update_rect();
      return shape;
    }

    void DrawMovingGradient(webrtc::I420Buffer &buffer, uint32_t frame) {
      const int width = buffer.width();
      const int height = buffer.height();
      for (int y = 0; y < height; ++y) {
        auto *row = buffer.MutableDataY() + (static_cast<std::ptrdiff_t>(y) * buffer.StrideY());
        for (int x = 0; x < width; ++x) {
          row[x] = static_cast<uint8_t>(x + y + (frame * 4));
        }
      }
    }

    void DrawDriftingColors(webrtc::I420Buffer &buffer, uint32_t frame) {
      constexpr uint32_t chromaRange = 128;
      constexpr int uBase = 64;
      constexpr int vBase = 192;
      const auto rows = static_cast<size_t>(buffer.ChromaHeight());
      std::memset(buffer.MutableDataU(), static_cast<int>(uBase + (frame % chromaRange)),
                  static_cast<size_t>(buffer.StrideU()) * rows);
      std::memset(buffer.MutableDataV(), static_cast<int>(vBase - (frame % chromaRange)),
                  static_cast<size_t>(buffer.StrideV()) * rows);
    }

    void DrawMovingWhiteBlock(webrtc::I420Buffer &buffer, uint32_t frame) {
      constexpr int white = 255;
      constexpr uint32_t speed = 8;
      const int side = std::min(buffer.width(), buffer.height()) / 4;
      const int left = static_cast<int>((frame * speed) % std::max(1, buffer.width() - side));
      const int top = buffer.height() / 3;
      for (int y = top; y < top + side; ++y) {
        std::memset(buffer.MutableDataY() + (static_cast<std::ptrdiff_t>(y) * buffer.StrideY()) + left, white, side);
      }
    }

  } // namespace

  RTCVideoTrackSource::RTCVideoTrackSource(bool isScreencast, std::optional<bool> needsDenoising)
      : _isScreencast(isScreencast), _needsDenoising(needsDenoising) {}

  RTCVideoTrackSource::~RTCVideoTrackSource() {
    if (_device) {
      _device->CameraDestroyed();
    }
  }

  void RTCVideoTrackSource::StartCamera(int width, int height, double frameRate) {
    if (!_device) {
      _device = std::make_shared<TrackDevice>(TrackDevice::Kind::kCamera, this);
    }
    constexpr double usPerSecond = 1e6;
    auto interval = std::chrono::microseconds(static_cast<int64_t>(usPerSecond / frameRate));
    const std::scoped_lock lock(_cameraMutex);
    // race: the previous camera stops first, so one thread draws at a time
    _camera = nullptr;
    _cameraWidth = width;
    _cameraHeight = height;
    _cameraFrameRate = frameRate;
    _camera = std::make_unique<PacedThread>();
    // race: the thread holds no reference to the source, so the source isn't destroyed on it
    _camera->Start(interval,
                   [this, width, height, frame = uint32_t{0}]() mutable { PushMovingPattern(width, height, frame++); });
  }

  bool RTCVideoTrackSource::IsCamera(int *width, int *height, double *frameRate) {
    const std::scoped_lock lock(_cameraMutex);
    if (!_camera) {
      return false;
    }
    *width = _cameraWidth;
    *height = _cameraHeight;
    *frameRate = _cameraFrameRate;
    return true;
  }

  void RTCVideoTrackSource::PushMovingPattern(int width, int height, uint32_t frame) {
    auto buffer = _drawPool.CreateI420(width, height);
    DrawMovingGradient(*buffer, frame);
    DrawDriftingColors(*buffer, frame);
    DrawMovingWhiteBlock(*buffer, frame);

    PushFrame(
        webrtc::VideoFrame::Builder().set_video_frame_buffer(buffer).set_timestamp_us(webrtc::TimeMicros()).build());
  }

  void RTCVideoTrackSource::PushFrame(const webrtc::VideoFrame &frame) {
    const bool widthChanged = _width.exchange(frame.width()) != frame.width();
    const bool heightChanged = _height.exchange(frame.height()) != frame.height();
    if (widthChanged || heightChanged) {
      _promptBlackFrames = kPromptBlackFrames;
    }
    BroadcastToEnabledTracks(frame);
    const bool blackWanted = _blackBroadcaster.frame_wanted() || _blackUnadapted.frame_wanted();
    if (blackWanted && IsBlackFrameDue()) {
      _blackUnadapted.OnFrame(frame);
      _blackBroadcaster.OnFrame(WithSizeAnyEncoderTakes(frame));
    }
  }

  bool RTCVideoTrackSource::IsBlackFrameDue() {
    const auto now = webrtc::TimeMillis();
    if (_promptBlackFrames > 0) {
      _promptBlackFrames--;
      _lastBlackMs = now;
      return true;
    }
    auto last = _lastBlackMs.load();
    return now - last >= kBlackIntervalMs && _lastBlackMs.compare_exchange_strong(last, now);
  }

  void RTCVideoTrackSource::BroadcastToEnabledTracks(const webrtc::VideoFrame &frame) {
    _unadapted.OnFrame(frame);
    if (!_broadcaster.frame_wanted()) {
      return;
    }
    auto adapted = AdaptFrame(_adapter, _scalePool, frame);
    if (adapted && IsEncodableSize(*adapted)) {
      _broadcaster.OnFrame(*adapted);
    } else {
      _broadcaster.OnDiscardedFrame();
    }
  }

  void RTCVideoTrackSource::EndOnSignalingThread() {
    if (!_ended.exchange(true)) {
      FireOnChanged();
    }
  }

  bool RTCVideoTrackSource::GetStats(Stats *stats) {
    if (_width == 0) {
      return false;
    }
    stats->input_width = _width;
    stats->input_height = _height;
    return true;
  }

  void RTCVideoTrackSource::AddOrUpdateSink(webrtc::VideoSinkInterface<webrtc::VideoFrame> *sink,
                                            const webrtc::VideoSinkWants &wants) {
    const bool local = LocalVideoSink::Is(sink);
    auto *broadcaster = local ? &_unadapted : &_broadcaster;
    if (wants.black_frames) {
      broadcaster = local ? &_blackUnadapted : &_blackBroadcaster;
    }
    const std::scoped_lock lock(_sinksMutex);
    auto [it, added] = _sinks.try_emplace(sink, broadcaster);
    const bool moved = !added && it->second != broadcaster;
    if (moved) {
      it->second->RemoveSink(sink);
      it->second = broadcaster;
    }
    broadcaster->AddOrUpdateSink(sink, wants);
    if (wants.black_frames && (added || moved)) {
      _promptBlackFrames = kPromptBlackFrames;
    }
    _adapter.OnSinkWants(_broadcaster.wants());
  }

  void RTCVideoTrackSource::RemoveSink(webrtc::VideoSinkInterface<webrtc::VideoFrame> *sink) {
    const std::scoped_lock lock(_sinksMutex);
    auto it = _sinks.find(sink);
    if (it == _sinks.end()) {
      return;
    }
    it->second->RemoveSink(sink);
    _sinks.erase(it);
    _adapter.OnSinkWants(_broadcaster.wants());
  }

} // namespace python_webrtc
