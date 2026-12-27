//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_AUDIO_TRACK_SOURCE_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_AUDIO_TRACK_SOURCE_H_

#include <atomic>
#include <cstdint>
#include <memory>
#include <mutex>
#include <vector>

#include <api/media_stream_interface.h>
#include <api/notifier.h>
#include <common_audio/resampler/include/push_resampler.h>
#include <rtc_base/thread_annotations.h>

#include "../media/continuous_resampler.h"
#include "../media/track_device.h"
#include "../utils/paced_thread.h"

namespace python_webrtc {

  class RTCAudioTrackSource : public webrtc::Notifier<webrtc::AudioSourceInterface> {
  public:
    RTCAudioTrackSource() = default;

    void StartMicrophone();

    std::shared_ptr<TrackDevice> device() { return _device; }

    SourceState state() const override;

    bool remote() const override;

    void PushSamples(const void *samples, int bitsPerSample, int sampleRate, size_t channels, size_t frames,
                     int64_t captureTimeMs);

    // libwebrtc: the tracks observe their source on the signaling thread
    void EndOnSignalingThread();

    void AddSink(webrtc::AudioTrackSinkInterface * /*unused*/) override;

    void RemoveSink(webrtc::AudioTrackSinkInterface * /*unused*/) override;

  private:
    struct EncodableSamples {
      std::vector<int16_t> samples;
      int sampleRate;
      size_t channels;
      size_t frames;
    };

    EncodableSamples ToEncodable(const int16_t *samples, int sampleRate, size_t channels, size_t frames)
        RTC_EXCLUSIVE_LOCKS_REQUIRED(_sinkMutex);

    // race: sinks are removed, and maybe destroyed, on other threads than the one pushing
    std::mutex _sinkMutex;
    std::vector<webrtc::AudioTrackSinkInterface *> _sinks RTC_GUARDED_BY(_sinkMutex);
    webrtc::PushResampler<int16_t> _resampler RTC_GUARDED_BY(_sinkMutex);
    std::unique_ptr<ContinuousResampler> _unevenRateResampler RTC_GUARDED_BY(_sinkMutex);
    std::atomic<bool> _ended{false};
    std::shared_ptr<TrackDevice> _device;

    // race: declared last, so that its thread stops before the rest is destroyed
    PacedThread _microphone;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_AUDIO_TRACK_SOURCE_H_
