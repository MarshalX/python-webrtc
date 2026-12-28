//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_TRACK_GENERATOR_H_
#define PYTHON_WEBRTC_INTERFACES_TRACK_GENERATOR_H_

#include <atomic>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>
#include <rtc_base/timestamp_aligner.h>

#include <pybind11/pybind11.h>

#include "../media/video_frame_buffer.h"
#include "../utils/native_object.h"
#include "media_stream_track.h"
#include "peer_connection_factory.h"
#include "rtc_audio_track_source.h"
#include "rtc_video_track_source.h"

namespace python_webrtc {

  class TrackGenerator : public NativeObject<TrackGenerator> {
  public:
    static constexpr const char *kName = "TrackGenerator";

    explicit TrackGenerator(const std::string &kind);

    static void Init(pybind11::module &m);

    std::shared_ptr<MediaStreamTrack> GetTrack() { return _track; }

    std::string GetKind() const { return _video ? "video" : "audio"; }

    bool GetLive();

    bool GetMuted();

    void SetMuted(bool muted);

    void WriteVideo(const std::shared_ptr<VideoFrameBuffer> &buffer, int64_t timestampUs, int rotation);

    void WriteAudio(const pybind11::bytes &interleavedPcm16, int sampleRate, size_t channels, size_t frames);

    void Close();

  private:
    std::shared_ptr<PeerConnectionFactory> _factory;
    const bool _video;
    webrtc::scoped_refptr<RTCVideoTrackSource> _videoSource;
    webrtc::scoped_refptr<RTCAudioTrackSource> _audioSource;
    std::shared_ptr<MediaStreamTrack> _track;
    std::shared_ptr<TrackDevice> _device = std::make_shared<TrackDevice>(TrackDevice::Kind::kGenerator);
    std::mutex _mutingMutex;
    std::atomic<bool> _muted = false;

    std::mutex _videoMutex;
    webrtc::TimestampAligner _aligner RTC_GUARDED_BY(_videoMutex);
    int64_t _lastCaptureMs RTC_GUARDED_BY(_videoMutex) = 0;

    std::mutex _audioMutex;
    std::vector<int16_t> _pendingSamples RTC_GUARDED_BY(_audioMutex);
    int _pendingRate RTC_GUARDED_BY(_audioMutex) = 0;
    size_t _pendingChannels RTC_GUARDED_BY(_audioMutex) = 0;
    int _hundredthsOfSampleOwed RTC_GUARDED_BY(_audioMutex) = 0;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_TRACK_GENERATOR_H_
