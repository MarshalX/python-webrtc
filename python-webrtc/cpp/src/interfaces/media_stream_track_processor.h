//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_TRACK_PROCESSOR_H_
#define PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_TRACK_PROCESSOR_H_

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
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

#include "../media/local_audio_sink.h"
#include "../media/local_video_sink.h"
#include "../media/video_frame_buffer.h"
#include "../utils/binding.h"
#include "../utils/native_object.h"
#include "../utils/waking_queue.h"
#include "media_stream_track.h"

namespace python_webrtc {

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

    pybind11::object ReadVideo();

    pybind11::object ReadAudio();

    void Cancel();

    void AckWakeup();

    bool GetEnded() const { return _queue.Ended(); }

    uint64_t GetTotalFrames() { return _queue.PushedCount(); }

    uint64_t GetDiscardedFrames() { return _queue.DroppedCount(); }

    void OnFrame(const webrtc::VideoFrame &frame) override;

    void OnData(const void *audioData, int bitsPerSample, int sampleRate, size_t channels, size_t frames) override;

    void OnData(const void *audioData, int bitsPerSample, int sampleRate, size_t channels, size_t frames,
                std::optional<int64_t> absoluteCaptureTimestampMs) override;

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

    struct ReceivedTime {
      int64_t timestampUs;
      int64_t rtpTicks;
    };

    void Push(Item item);

    std::optional<WakingQueue<Item>::Popped> Pop();

    // libwebrtc: the track is a proxy the threads of the factory run, so both are kept
    std::shared_ptr<MediaStreamTrack> _trackWrapper;
    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> _track;
    const bool _video;

    WakingQueue<Item> _queue;
    webrtc::RtpTimestampUnwrapper _rtpUnwrapper;
    std::optional<ReceivedTime> _firstReceived;

    // race: held while waiting for the track's thread, so only Python and the destructor take it
    std::mutex _attachMutex;
    bool _sinkAttached RTC_GUARDED_BY(_attachMutex) = false;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_TRACK_PROCESSOR_H_
