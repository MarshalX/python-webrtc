//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_VIDEO_TRACK_SOURCE_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_VIDEO_TRACK_SOURCE_H_

#include <atomic>
#include <cstdint>
#include <map>
#include <memory>
#include <mutex>
#include <optional>

#include <api/media_stream_interface.h>
#include <api/notifier.h>
#include <api/video/video_adapter.h>
#include <api/video/video_broadcaster.h>
#include <api/video/video_frame.h>
#include <rtc_base/thread_annotations.h>

#include "../media/frame_buffer_pool.h"
#include "../media/track_device.h"
#include "../utils/paced_thread.h"

namespace python_webrtc {

  class RTCVideoTrackSource : public webrtc::Notifier<webrtc::VideoTrackSourceInterface> {
  public:
    RTCVideoTrackSource(bool isScreencast, std::optional<bool> needsDenoising);

    ~RTCVideoTrackSource() override;

    RTCVideoTrackSource(const RTCVideoTrackSource &) = delete;
    RTCVideoTrackSource &operator=(const RTCVideoTrackSource &) = delete;

    void StartCamera(int width, int height, double frameRate);

    bool IsCamera(int *width, int *height, double *frameRate);

    std::shared_ptr<TrackDevice> device() { return _device; }

    void PushFrame(const webrtc::VideoFrame &frame);

    SourceState state() const override { return _ended ? kEnded : kLive; }

    // libwebrtc: the tracks observe their source on the signaling thread
    void EndOnSignalingThread();

    bool remote() const override { return false; }

    bool is_screencast() const override { return _isScreencast; }

    std::optional<bool> needs_denoising() const override { return _needsDenoising; }

    bool GetStats(Stats *stats) override;

    void AddOrUpdateSink(webrtc::VideoSinkInterface<webrtc::VideoFrame> *sink,
                         const webrtc::VideoSinkWants &wants) override;

    void RemoveSink(webrtc::VideoSinkInterface<webrtc::VideoFrame> *sink) override;

    bool SupportsEncodedOutput() const override { return false; }

    void GenerateKeyFrame() override {}

    void AddEncodedSink(webrtc::VideoSinkInterface<webrtc::RecordableEncodedFrame> *sink) override {}

    void RemoveEncodedSink(webrtc::VideoSinkInterface<webrtc::RecordableEncodedFrame> *sink) override {}

  private:
    void PushMovingPattern(int width, int height, uint32_t frame);

    void BroadcastToEnabledTracks(const webrtc::VideoFrame &frame);

    bool IsBlackFrameDue();

    const bool _isScreencast;
    const std::optional<bool> _needsDenoising;
    webrtc::VideoBroadcaster _broadcaster;
    webrtc::VideoAdapter _adapter;
    FrameBufferPool _drawPool;
    FrameBufferPool _scalePool;
    webrtc::VideoBroadcaster _unadapted;
    webrtc::VideoBroadcaster _blackBroadcaster;
    webrtc::VideoBroadcaster _blackUnadapted;
    std::mutex _sinksMutex;
    std::map<webrtc::VideoSinkInterface<webrtc::VideoFrame> *, webrtc::VideoBroadcaster *>
        _sinks RTC_GUARDED_BY(_sinksMutex);
    std::atomic<int64_t> _lastBlackMs{0};
    std::atomic<int> _promptBlackFrames{0};
    std::atomic<int> _width{0};
    std::atomic<int> _height{0};
    std::atomic<bool> _ended{false};

    std::shared_ptr<TrackDevice> _device;
    std::mutex _cameraMutex;
    int _cameraWidth RTC_GUARDED_BY(_cameraMutex) = 0;
    int _cameraHeight RTC_GUARDED_BY(_cameraMutex) = 0;
    double _cameraFrameRate RTC_GUARDED_BY(_cameraMutex) = 0;
    // race: declared last, so that its thread stops before the rest is destroyed
    std::unique_ptr<PacedThread> _camera RTC_GUARDED_BY(_cameraMutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_VIDEO_TRACK_SOURCE_H_
