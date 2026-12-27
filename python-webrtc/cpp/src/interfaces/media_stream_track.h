//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_TRACK_H_
#define PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_TRACK_H_

#include <atomic>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <tuple>
#include <vector>

#include <api/media_stream_interface.h>
#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

#include "../enums/enums.h"
#include "../media/track_device.h"
#include "../media/track_monitor.h"
#include "../utils/binding.h"
#include "../utils/held_events.h"
#include "../utils/native_object.h"
#include "../utils/surfaced.h"
#include "peer_connection_factory.h"
#include "registry.h"

namespace python_webrtc {

  class TrackEndObserver {
  public:
    virtual ~TrackEndObserver() = default;

    virtual void OnTrackEnded() = 0;
  };

  class MediaStreamTrack : public webrtc::ObserverInterface,
                           public NativeObject<MediaStreamTrack>,
                           public Emitter<MediaStreamTrack> {
  public:
    static constexpr const char *kName = "MediaStreamTrack";

    explicit MediaStreamTrack(std::shared_ptr<PeerConnectionFactory> factory,
                              webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> track);

    ~MediaStreamTrack() override;

    MediaStreamTrack(const MediaStreamTrack &) = delete;
    MediaStreamTrack &operator=(const MediaStreamTrack &) = delete;

    static void Init(pybind11::module &m);

    static Registry<MediaStreamTrack, webrtc::MediaStreamTrackInterface> &registry();

    using BoundMailboxId = uint64_t;

    std::optional<BoundMailboxId> Stop();

    void OnChanged() override RTC_RUN_ON(_factory->signalingThread());

    void OnPeerConnectionClosed();

    bool GetEnabled();

    void SetEnabled(bool enabled);

    std::string GetId();

    // libwebrtc: the stats refer to a track by this id
    std::string GetNativeId();

    std::string GetLabel();

    void SetLabel(const std::string &label);

    webrtc::MediaType GetKind();

    webrtc::MediaStreamTrackInterface::TrackState GetReadyState();

    bool GetMuted();

    void MarkRemote();

    bool IsRemote();

    bool IsStopped() const;

    void SetMuted(bool muted);

    void SurfaceMuted(bool muted);

    void SurfaceEnded();

    // spec: an operation that ends the track, like setting a description, resolves before the ended event
    void HoldEnded();

    void ReleaseEnded();

    std::shared_ptr<MediaStreamTrack> Clone();

    pybind11::dict GetSettings();

    using Width = int;
    using Height = int;
    using FrameRate = double;
    using CameraMode = std::tuple<Width, Height, FrameRate>;

    std::optional<CameraMode> GetCameraMode();

    using Reconfigured = bool;

    Reconfigured ReconfigureCamera(int width, int height, double frameRate);

    std::optional<std::string> GetConstraints();

    void SetConstraints(std::optional<std::string> constraints);

    std::string GetContentHint();

    void SetContentHint(const std::string &hint);

    void AddEndObserver(const std::shared_ptr<TrackEndObserver> &observer);

    bool ended() { return _ended; }

    bool active() { return !_ended && _track->state() == webrtc::MediaStreamTrackInterface::TrackState::kLive; }

    const std::shared_ptr<PeerConnectionFactory> &factory() { return _factory; }

    webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> track() { return _track; }

    webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> SentTrack();

    explicit operator webrtc::scoped_refptr<webrtc::AudioTrackInterface>();

    explicit operator webrtc::scoped_refptr<webrtc::VideoTrackInterface>();

  private:
    void StopOnSignalingThread() RTC_RUN_ON(_factory->signalingThread());

    void EndOnSignalingThread() RTC_RUN_ON(_factory->signalingThread());

    void NotifyEnded();

    void AttachMonitor() RTC_RUN_ON(_factory->signalingThread());

    void DetachMonitor() RTC_RUN_ON(_factory->signalingThread());

    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> _track;

    bool _observing RTC_GUARDED_BY(_factory->signalingThread()) = false;

    std::atomic<bool> _ended = false;
    std::atomic<bool> _enabled = false;
    std::atomic<bool> _muted = false;
    Surfaced<bool> _surfacedMuted;
    Surfaced<bool> _surfacedEnded;
    HeldEvents _heldEnded;

    std::mutex _idMutex;
    std::optional<std::string> _remoteId RTC_GUARDED_BY(_idMutex);
    std::string _label RTC_GUARDED_BY(_idMutex);
    std::atomic<bool> _stoppedByApplication = false;

    const std::shared_ptr<TrackDevice> _device;
    TrackMonitor _monitor;
    bool _monitoring RTC_GUARDED_BY(_factory->signalingThread()) = false;
    std::mutex _constraintsMutex;
    std::optional<std::string> _constraints RTC_GUARDED_BY(_constraintsMutex);
    // libwebrtc: only video tracks have a content hint
    std::mutex _contentHintMutex;
    std::string _audioContentHint RTC_GUARDED_BY(_contentHintMutex);

    std::mutex _endObserversMutex;
    std::vector<std::weak_ptr<TrackEndObserver>> _endObservers RTC_GUARDED_BY(_endObserversMutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_TRACK_H_
