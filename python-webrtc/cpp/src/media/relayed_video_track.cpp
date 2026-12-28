//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "relayed_video_track.h"

#include <utility>

#include <rtc_base/time_utils.h>

#include "../utils/libwebrtc_thread.h"
#include "frame_adaptation.h"

namespace python_webrtc {

  RelayedVideoTrack::RelayedVideoTrack(webrtc::scoped_refptr<webrtc::VideoTrackInterface> track,
                                       webrtc::Thread *workerThread)
      : _track(std::move(track)), _workerThread(workerThread) {}

  RelayedVideoTrack::~RelayedVideoTrack() {
    AssertInSanitizerBuilds(_sinks.empty(), "a relayed track is destroyed with sinks attached");
  }

  void RelayedVideoTrack::AddOrUpdateSink(webrtc::VideoSinkInterface<webrtc::VideoFrame> *sink,
                                          const webrtc::VideoSinkWants &wants) {
    AssertRunsOn(_workerThread);
    auto &restamper = _sinks[sink];
    if (!restamper) {
      restamper = std::make_unique<Restamper>(sink);
    }
    restamper->OnSinkWants(wants);
    webrtc::VideoSinkWants delivered;
    delivered.rotation_applied = wants.rotation_applied;
    delivered.black_frames = wants.black_frames;
    _track->AddOrUpdateSink(restamper.get(), delivered);
  }

  void RelayedVideoTrack::RemoveSink(webrtc::VideoSinkInterface<webrtc::VideoFrame> *sink) {
    AssertRunsOn(_workerThread);
    auto node = _sinks.extract(sink);
    if (!node.empty()) {
      _track->RemoveSink(node.mapped().get());
    }
  }

  void RelayedVideoTrack::Restamper::OnFrame(const webrtc::VideoFrame &frame) {
    webrtc::VideoFrame restamped = frame;
    restamped.set_timestamp_us(_aligner.TranslateTimestamp(frame.timestamp_us(), webrtc::TimeMicros()));
    restamped.set_ntp_time_ms(0);
    auto adapted = AdaptFrame(_adapter, _pool, restamped);
    if (adapted) {
      _sink->OnFrame(*adapted);
    } else {
      _sink->OnDiscardedFrame();
    }
  }

} // namespace python_webrtc
