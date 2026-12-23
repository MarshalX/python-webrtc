//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_MEDIA_STREAM_TRACK_PROCESSOR_H_
#define PYTHON_WEBRTC_MEDIA_MEDIA_STREAM_TRACK_PROCESSOR_H_

#include <atomic>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <optional>
#include <variant>
#include <vector>

#include <api/media_stream_interface.h>
#include <api/video/video_frame.h>
#include <api/video/video_sink_interface.h>
#include <rtc_base/numerics/sequence_number_unwrapper.h>

#include <pybind11/pybind11.h>

#include "../interfaces/media_stream_track.h"
#include "../utils/mailbox.h"
#include "../utils/native_object.h"
#include "local_audio_sink.h"
#include "local_video_sink.h"
#include "video_frame_buffer.h"

namespace python_webrtc {

  // Queues the media of a track for Python (webrtc.MediaStreamTrackProcessor), which is woken with "_ready"
  class MediaStreamTrackProcessor : public NativeObject<MediaStreamTrackProcessor>,
                                    public Emitter<MediaStreamTrackProcessor>,
                                    public TrackEndObserver,
                                    public LocalVideoSink,
                                    public LocalAudioSink {
  public:
    static constexpr const char *kName = "MediaStreamTrackProcessor";

    static std::shared_ptr<MediaStreamTrackProcessor> Create(const std::shared_ptr<MediaStreamTrack> &track,
                                                             size_t maxBufferSize);

    ~MediaStreamTrackProcessor() override;

    MediaStreamTrackProcessor(const MediaStreamTrackProcessor &) = delete;
    MediaStreamTrackProcessor &operator=(const MediaStreamTrackProcessor &) = delete;

    static void Init(pybind11::module &m);

    // the oldest media queued: (VideoFrameBuffer, timestampUs, rotation, rtpTimestamp) or
    // (bytes, bitsPerSample, sampleRate, channels, frames, timestampUs, discardedFrames), or None
    pybind11::object Read();

    // stops receiving media, dropping what's queued
    void Cancel();

    // Python got the wakeup: the next media wakes it again (one wakeup at most is on its way)
    void AckWakeup();

    bool GetEnded();

    uint64_t GetTotalFrames() { return _totalFrames; }

    uint64_t GetDiscardedFrames() { return _discardedFrames; }

    // VideoSinkInterface
    void OnFrame(const webrtc::VideoFrame &frame) override;

    // AudioTrackSinkInterface
    void OnData(const void *audioData, int bitsPerSample, int sampleRate, size_t channels, size_t frames) override;

    void OnData(const void *audioData, int bitsPerSample, int sampleRate, size_t channels, size_t frames,
                std::optional<int64_t> absoluteCaptureTimestampMs) override;

    // TrackEndObserver
    void OnTrackEnded() override;

  private:
    friend class NativeObject<MediaStreamTrackProcessor>;

    MediaStreamTrackProcessor(std::shared_ptr<MediaStreamTrack> track, size_t maxBufferSize);

    void Attach();

    void Detach();

    struct VideoItem {
      webrtc::scoped_refptr<webrtc::VideoFrameBuffer> buffer;
      int64_t timestampUs;
      int rotation;
      // of a received frame, 0 for a local one
      uint32_t rtpTimestamp;
    };

    struct AudioItem {
      std::vector<uint8_t> data;
      int bitsPerSample;
      int sampleRate;
      size_t channels;
      size_t frames;
      int64_t timestampUs;
    };

    using Item = std::variant<VideoItem, AudioItem>;

    void Push(Item item);

    bool ArmWakeLocked();

    // the wrapper keeps the track, and the threads of the factory run its proxy
    std::shared_ptr<MediaStreamTrack> _trackWrapper;
    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> _track;
    const bool _video;
    const size_t _maxBufferSize;

    std::mutex _mutex;
    std::deque<Item> _queue;
    bool _ended = false;
    // a wakeup is on its way to Python
    bool _wakePending = false;
    // the timestamps of received video, from their RTP timestamps: their render times may repeat
    webrtc::RtpTimestampUnwrapper _rtpUnwrapper;
    std::optional<std::pair<int64_t, int64_t>> _firstReceived;
    std::atomic<uint64_t> _totalFrames = 0;
    std::atomic<uint64_t> _discardedFrames = 0;

    // the sink is registered with the track; changed by Python and the destructor only
    std::mutex _attachMutex;
    bool _attached = false;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_MEDIA_STREAM_TRACK_PROCESSOR_H_
