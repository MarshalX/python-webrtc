//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_TRACK_MONITOR_H_
#define PYTHON_WEBRTC_MEDIA_TRACK_MONITOR_H_

#include <algorithm>
#include <array>
#include <cstdint>
#include <mutex>
#include <optional>

#include <api/media_stream_interface.h>
#include <api/video/video_frame.h>
#include <api/video/video_sink_interface.h>
#include <rtc_base/thread_annotations.h>
#include <rtc_base/time_utils.h>

#include "local_audio_sink.h"
#include "local_video_sink.h"

namespace python_webrtc {

  class TrackMonitor : public LocalVideoSink, public LocalAudioSink {
  public:
    struct Video {
      int width;
      int height;
      std::optional<double> frameRate;
    };

    struct Audio {
      int sampleRate;
      int channels;
      int bitsPerSample;
    };

    void OnFrame(const webrtc::VideoFrame &frame) override {
      auto now = webrtc::TimeMicros();
      const std::scoped_lock lock(_mutex);
      if (_video && (_video->width != frame.width() || _video->height != frame.height())) {
        RestartFrameRate();
      }
      _video = Video{.width = frame.width(), .height = frame.height(), .frameRate = std::nullopt};
      _arrivalsUs[_arrivalCount % _arrivalsUs.size()] = now;
      _arrivalCount++;
    }

    // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): libwebrtc's signature
    void OnData(const void * /*audioData*/, int bitsPerSample, int sampleRate, size_t channels,
                size_t /*frames*/) override {
      const std::scoped_lock lock(_mutex);
      _audio = Audio{.sampleRate = sampleRate, .channels = static_cast<int>(channels), .bitsPerSample = bitsPerSample};
    }

    void OnData(const void *audioData, int bitsPerSample, int sampleRate, size_t channels, size_t frames,
                std::optional<int64_t> /*absoluteCaptureTimestampMs*/) override {
      OnData(audioData, bitsPerSample, sampleRate, channels, frames);
    }

    std::optional<Video> video() {
      const std::scoped_lock lock(_mutex);
      if (!_video) {
        return std::nullopt;
      }
      auto video = *_video;
      const size_t samples = std::min<size_t>(_arrivalCount, _arrivalsUs.size());
      if (samples >= 2) {
        auto last = _arrivalsUs[(_arrivalCount - 1) % _arrivalsUs.size()];
        auto first = _arrivalsUs[(_arrivalCount - samples) % _arrivalsUs.size()];
        const bool stillArriving = webrtc::TimeMicros() - last < webrtc::kNumMicrosecsPerSec;
        if (last > first && stillArriving) {
          video.frameRate =
              static_cast<double>((samples - 1) * webrtc::kNumMicrosecsPerSec) / static_cast<double>(last - first);
        }
      }
      return video;
    }

    std::optional<Audio> audio() {
      const std::scoped_lock lock(_mutex);
      return _audio;
    }

  private:
    void RestartFrameRate() RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex) { _arrivalCount = 0; }

    std::mutex _mutex;
    std::optional<Video> _video RTC_GUARDED_BY(_mutex);
    std::optional<Audio> _audio RTC_GUARDED_BY(_mutex);
    static constexpr size_t kTimedFrames = 30;
    std::array<int64_t, kTimedFrames> _arrivalsUs RTC_GUARDED_BY(_mutex){};
    size_t _arrivalCount RTC_GUARDED_BY(_mutex) = 0;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_TRACK_MONITOR_H_
