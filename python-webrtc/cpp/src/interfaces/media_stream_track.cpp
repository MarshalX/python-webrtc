//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "media_stream_track.h"

#include <cmath>
#include <rtc_base/crypto_random.h>

#include "../media/relayed_video_track.h"
#include "../utils/fork.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"
#include "../utils/parking.h"
#include "rtc_video_track_source.h"

namespace python_webrtc {

  MediaStreamTrack::MediaStreamTrack(std::shared_ptr<PeerConnectionFactory> factory,
                                     webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> track)
      : _factory(std::move(factory)), _track(std::move(track)), _device(TrackDevice::Find(_track.get())) {
    _surfacedEnded.ShowUntilFirstEvent(false);
    _factory->signalingThread()->PostTask(Guard([this]() {
      AssertRunsOn(_factory->signalingThread());
      _track->RegisterObserver(this);
      _observing = true;
      AttachMonitor();
      if (_track->state() == webrtc::MediaStreamTrackInterface::TrackState::kEnded) {
        EndOnSignalingThread();
      }
    }));
  }

  MediaStreamTrack::~MediaStreamTrack() {
    // race: the track notifies on this thread, so it doesn't call back once this returns
    BlockingCallOn(_factory->signalingThread(), [this]() RTC_RUN_ON(_factory->signalingThread()) {
      DetachMonitor();
      if (_observing) {
        _track->UnregisterObserver(this);
        _observing = false;
      }
    });

    _track = nullptr;
  }

  void MediaStreamTrack::AttachMonitor() {
    if (_track->kind() == webrtc::MediaStreamTrackInterface::kVideoKind) {
      static_cast<webrtc::VideoTrackInterface *>(_track.get())->AddOrUpdateSink(&_monitor, webrtc::VideoSinkWants());
    } else {
      static_cast<webrtc::AudioTrackInterface *>(_track.get())->AddSink(&_monitor);
    }
    _monitoring = true;
  }

  void MediaStreamTrack::DetachMonitor() {
    if (!_monitoring) {
      return;
    }
    if (_track->kind() == webrtc::MediaStreamTrackInterface::kVideoKind) {
      static_cast<webrtc::VideoTrackInterface *>(_track.get())->RemoveSink(&_monitor);
    } else {
      static_cast<webrtc::AudioTrackInterface *>(_track.get())->RemoveSink(&_monitor);
    }
    _monitoring = false;
  }

  void MediaStreamTrack::Init(pybind11::module &m) {
    DefineBinding(pybind11::class_<MediaStreamTrack, Binding, std::shared_ptr<MediaStreamTrack>>(m, "MediaStreamTrack"))
        .def_property_readonly("_id", &MediaStreamTrack::Id)
        .def_property_readonly("_remote", nogil_fn(&MediaStreamTrack::IsRemote))
        .def_property_readonly("_stopped", &MediaStreamTrack::IsStopped)
        .def_property("enabled", nogil_fn(&MediaStreamTrack::GetEnabled), nogil_fn(&MediaStreamTrack::SetEnabled))
        .def_property_readonly("id", nogil_fn(&MediaStreamTrack::GetId))
        .def_property_readonly("label", nogil_fn(&MediaStreamTrack::GetLabel))
        .def_property_readonly("kind", nogil_fn(&MediaStreamTrack::GetKind))
        .def_property_readonly("readyState", nogil_fn(&MediaStreamTrack::GetReadyState))
        .def_property_readonly("muted", nogil_fn(&MediaStreamTrack::GetMuted))
        .def("clone", &MediaStreamTrack::Clone, nogil())
        .def("stop", &MediaStreamTrack::Stop, nogil())
        .def_property_readonly("_nativeId", nogil_fn(&MediaStreamTrack::GetNativeId))
        .def("_surfaceMuted", &MediaStreamTrack::SurfaceMuted, nogil(), pybind11::arg("muted"))
        .def("_surfaceEnded", &MediaStreamTrack::SurfaceEnded, nogil())
        .def("_setLabel", &MediaStreamTrack::SetLabel, nogil(), pybind11::arg("label"))
        .def("_settings", &MediaStreamTrack::GetSettings)
        .def("_camera", &MediaStreamTrack::GetCameraMode, nogil())
        .def("_reconfigureCamera", &MediaStreamTrack::ReconfigureCamera, nogil(), pybind11::arg("width"),
             pybind11::arg("height"), pybind11::arg("frameRate"))
        .def_property("_constraints", nogil_fn(&MediaStreamTrack::GetConstraints),
                      nogil_fn(&MediaStreamTrack::SetConstraints))
        .def_property("contentHint", nogil_fn(&MediaStreamTrack::GetContentHint),
                      nogil_fn(&MediaStreamTrack::SetContentHint));
  }

  std::optional<MediaStreamTrack::BoundMailboxId> MediaStreamTrack::Stop() {
    _stoppedByApplication = true;
    _surfacedEnded.Clear();
    BlockingCallOn(_factory->signalingThread(),
                   [this]() RTC_RUN_ON(_factory->signalingThread()) { StopOnSignalingThread(); });
    return Unbind();
  }

  void MediaStreamTrack::StopOnSignalingThread() {
    if (_observing) {
      _track->UnregisterObserver(this);
      _observing = false;
    }
    if (!_ended) {
      _enabled = _track->enabled();
    }
    _ended = true;
    // libwebrtc: the sinks of a disabled track get black or silence, while its clones keep the media
    _track->set_enabled(false);
    if (_device) {
      _device->Ended(_track.get());
    }
    NotifyEnded();
  }

  void MediaStreamTrack::AddEndObserver(const std::shared_ptr<TrackEndObserver> &observer) {
    {
      const std::scoped_lock lock(_endObserversMutex);
      if (!_ended) {
        _endObservers.push_back(observer);
        return;
      }
    }
    observer->OnTrackEnded();
  }

  void MediaStreamTrack::NotifyEnded() {
    std::vector<std::weak_ptr<TrackEndObserver>> observers;
    {
      const std::scoped_lock lock(_endObserversMutex);
      observers.swap(_endObservers);
    }
    for (auto &observer : observers) {
      if (auto locked = observer.lock()) {
        locked->OnTrackEnded();
      }
    }
  }

  void MediaStreamTrack::OnChanged() {
    AssertRunsOn(_factory->signalingThread());
    if (_track->state() == webrtc::MediaStreamTrackInterface::TrackState::kEnded) {
      EndOnSignalingThread();
    }
  }

  void MediaStreamTrack::EndOnSignalingThread() {
    if (_ended) {
      return;
    }
    const bool firesEnded = !_stoppedByApplication;
    if (firesEnded) {
      _surfacedEnded.KeepShowing(IsBound(), false);
    }
    StopOnSignalingThread();
    if (firesEnded) {
      _heldEnded.Emit([this]() { Emit("ended"); });
    }
  }

  void MediaStreamTrack::OnPeerConnectionClosed() {
    // spec: close() ends the tracks with "disappear" false, so they fire their ended event
    _surfacedMuted.Clear();
    BlockingCallOn(_factory->signalingThread(),
                   [this]() RTC_RUN_ON(_factory->signalingThread()) { EndOnSignalingThread(); });
  }

  void MediaStreamTrack::MarkRemote() {
    const std::scoped_lock lock(_idMutex);
    const bool alreadyMarked = _remoteId.has_value();
    if (alreadyMarked) {
      return;
    }
    // spec: a remote track is muted until media arrives
    _muted = true;
    // libwebrtc: every receiver of a track has the id of the description, so each gets one of its own
    _remoteId = webrtc::CreateRandomUuid();
    _label = _track->kind() == webrtc::MediaStreamTrackInterface::kAudioKind ? "remote audio" : "remote video";
  }

  bool MediaStreamTrack::IsRemote() {
    const std::scoped_lock lock(_idMutex);
    return _remoteId.has_value();
  }

  void MediaStreamTrack::SetMuted(bool muted) {
    if (_ended || _muted == muted) {
      return;
    }
    _surfacedMuted.KeepShowing(IsBound(), !muted);
    const bool changed = _muted.exchange(muted) != muted;
    if (changed) {
      // race: a pin after this point would let a thread read the new value before its event
      Parking::StopHereIfHeld(muted ? "track.mute" : "track.unmute");
      Emit(muted ? "mute" : "unmute", muted);
    }
  }

  void MediaStreamTrack::SurfaceMuted(bool muted) {
    _surfacedMuted.Show(muted);
  }

  void MediaStreamTrack::HoldEnded() {
    _heldEnded.Hold();
  }

  void MediaStreamTrack::ReleaseEnded() {
    _heldEnded.Release();
  }

  bool MediaStreamTrack::IsStopped() const {
    return _stoppedByApplication;
  }

  void MediaStreamTrack::SurfaceEnded() {
    _surfacedEnded.Clear();
    Unbind();
  }

  bool MediaStreamTrack::GetEnabled() {
    return _ended ? _enabled.load() : _track->enabled();
  }

  void MediaStreamTrack::SetEnabled(bool enabled) {
    if (_ended) {
      _enabled = enabled;
    } else {
      _track->set_enabled(enabled);
    }
  }

  std::string MediaStreamTrack::GetId() {
    const std::scoped_lock lock(_idMutex);
    return _remoteId ? *_remoteId : _track->id();
  }

  std::string MediaStreamTrack::GetNativeId() {
    return _track->id();
  }

  std::string MediaStreamTrack::GetLabel() {
    const std::scoped_lock lock(_idMutex);
    return _label;
  }

  void MediaStreamTrack::SetLabel(const std::string &label) {
    const std::scoped_lock lock(_idMutex);
    _label = label;
  }

  webrtc::MediaType MediaStreamTrack::GetKind() {
    if (_track->kind() == webrtc::MediaStreamTrackInterface::kAudioKind) {
      return webrtc::MediaType::AUDIO;
    }
    if (_track->kind() == webrtc::MediaStreamTrackInterface::kVideoKind) {
      return webrtc::MediaType::VIDEO;
    }

    return webrtc::MediaType::UNSUPPORTED;
  }

  webrtc::MediaStreamTrackInterface::TrackState MediaStreamTrack::GetReadyState() {
    const bool ended = _surfacedEnded.Read(IsBound(), [this]() {
      return _ended || _track->state() == webrtc::MediaStreamTrackInterface::TrackState::kEnded;
    });
    return ended ? webrtc::MediaStreamTrackInterface::TrackState::kEnded
                 : webrtc::MediaStreamTrackInterface::TrackState::kLive;
  }

  bool MediaStreamTrack::GetMuted() {
    return _surfacedMuted.Read(IsBound(), [this]() { return _muted.load(); });
  }

  pybind11::dict MediaStreamTrack::GetSettings() {
    std::optional<TrackMonitor::Video> measuredVideo;
    std::optional<TrackMonitor::Audio> measuredAudio;
    std::optional<CameraMode> selectedMode;
    {
      const gil_release release;
      measuredVideo = _monitor.video();
      measuredAudio = _monitor.audio();
      selectedMode = GetCameraMode();
    }
    pybind11::dict settings;
    if (_track->kind() == webrtc::MediaStreamTrackInterface::kVideoKind) {
      if (selectedMode) {
        auto [width, height, frameRate] = *selectedMode;
        settings["width"] = width;
        settings["height"] = height;
        settings["frame_rate"] = frameRate;
        settings["device"] = "camera";
      } else if (measuredVideo) {
        settings["width"] = measuredVideo->width;
        settings["height"] = measuredVideo->height;
        if (measuredVideo->frameRate) {
          settings["frame_rate"] = *measuredVideo->frameRate;
        }
      }
    } else {
      if (_device && _device->IsMicrophone()) {
        settings["device"] = "microphone";
      }
      if (measuredAudio) {
        settings["sample_rate"] = measuredAudio->sampleRate;
        settings["channel_count"] = measuredAudio->channels;
        settings["sample_size"] = measuredAudio->bitsPerSample;
      }
    }
    return settings;
  }

  std::optional<MediaStreamTrack::CameraMode> MediaStreamTrack::GetCameraMode() {
    if (!_device) {
      return std::nullopt;
    }
    int width{};
    int height{};
    double frameRate = NAN;
    const bool started =
        _device->WithCamera([&](RTCVideoTrackSource &camera) { return camera.IsCamera(&width, &height, &frameRate); });
    if (!started) {
      return std::nullopt;
    }
    return std::make_tuple(width, height, frameRate);
  }

  MediaStreamTrack::Reconfigured MediaStreamTrack::ReconfigureCamera(int width, int height, double frameRate) {
    if (!_device || _ended) {
      return false;
    }
    return _device->WithCamera([&](RTCVideoTrackSource &camera) {
      camera.StartCamera(width, height, frameRate);
      return true;
    });
  }

  std::optional<std::string> MediaStreamTrack::GetConstraints() {
    const std::scoped_lock lock(_constraintsMutex);
    return _constraints;
  }

  void MediaStreamTrack::SetConstraints(std::optional<std::string> constraints) {
    const std::scoped_lock lock(_constraintsMutex);
    _constraints = std::move(constraints);
  }

  std::string MediaStreamTrack::GetContentHint() {
    if (_track->kind() == webrtc::MediaStreamTrackInterface::kAudioKind) {
      const std::scoped_lock lock(_contentHintMutex);
      return _audioContentHint;
    }
    switch (static_cast<webrtc::VideoTrackInterface *>(_track.get())->content_hint()) {
    case webrtc::VideoTrackInterface::ContentHint::kFluid:
      return "motion";
    case webrtc::VideoTrackInterface::ContentHint::kDetailed:
      return "detail";
    case webrtc::VideoTrackInterface::ContentHint::kText:
      return "text";
    default:
      return "";
    }
  }

  void MediaStreamTrack::SetContentHint(const std::string &hint) {
    // spec: a hint of the other kind, or an unknown one, is ignored
    if (_track->kind() == webrtc::MediaStreamTrackInterface::kAudioKind) {
      if (hint.empty() || hint == "speech" || hint == "speaking" || hint == "music") {
        const std::scoped_lock lock(_contentHintMutex);
        _audioContentHint = hint;
      }
      return;
    }
    using ContentHint = webrtc::VideoTrackInterface::ContentHint;
    auto *track = static_cast<webrtc::VideoTrackInterface *>(_track.get());
    if (hint.empty()) {
      track->set_content_hint(ContentHint::kNone);
    } else if (hint == "motion") {
      track->set_content_hint(ContentHint::kFluid);
    } else if (hint == "detail") {
      track->set_content_hint(ContentHint::kDetailed);
    } else if (hint == "text") {
      track->set_content_hint(ContentHint::kText);
    }
  }

  std::shared_ptr<MediaStreamTrack> MediaStreamTrack::Clone() {
    auto label = webrtc::CreateRandomUuid();
    webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> clonedTrack = nullptr;

    if (_track->kind() == webrtc::MediaStreamTrackInterface::kAudioKind) {
      auto *audioTrack = dynamic_cast<webrtc::AudioTrackInterface *>(_track.get());
      clonedTrack = _factory->factory()->CreateAudioTrack(label, audioTrack->GetSource());
    } else {
      auto *videoTrack = dynamic_cast<webrtc::VideoTrackInterface *>(_track.get());
      clonedTrack = _factory->factory()->CreateVideoTrack(
          webrtc::scoped_refptr<webrtc::VideoTrackSourceInterface>(videoTrack->GetSource()), label);
    }

    if (_device) {
      TrackDevice::Register(clonedTrack.get(), _device);
    }
    auto clonedMediaStreamTrack = registry().GetOrCreate(_factory, clonedTrack);
    clonedMediaStreamTrack->SetLabel(GetLabel());
    // spec: it starts a clone enabled, but browsers copy the attribute
    clonedMediaStreamTrack->SetEnabled(GetEnabled());
    clonedMediaStreamTrack->SetContentHint(GetContentHint());
    clonedMediaStreamTrack->SetConstraints(GetConstraints());
    if (_ended) {
      clonedMediaStreamTrack->Stop();
    }
    return clonedMediaStreamTrack;
  }

  webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface> MediaStreamTrack::SentTrack() {
    if (_track->kind() != webrtc::MediaStreamTrackInterface::kVideoKind) {
      return _track;
    }
    webrtc::scoped_refptr<webrtc::VideoTrackInterface> video(static_cast<webrtc::VideoTrackInterface *>(_track.get()));
    if (!video->GetSource()->remote()) {
      return _track;
    }
    return webrtc::make_ref_counted<RelayedVideoTrack>(std::move(video), _factory->workerThread());
  }

  MediaStreamTrack::operator webrtc::scoped_refptr<webrtc::AudioTrackInterface>() {
    return webrtc::scoped_refptr<webrtc::AudioTrackInterface>(
        dynamic_cast<webrtc::AudioTrackInterface *>(_track.get()));
  }

  MediaStreamTrack::operator webrtc::scoped_refptr<webrtc::VideoTrackInterface>() {
    return webrtc::scoped_refptr<webrtc::VideoTrackInterface>(
        dynamic_cast<webrtc::VideoTrackInterface *>(_track.get()));
  }

  Registry<MediaStreamTrack, webrtc::MediaStreamTrackInterface> &MediaStreamTrack::registry() {
    static ForkLocal<Registry<MediaStreamTrack, webrtc::MediaStreamTrackInterface>> registry;
    return registry.Get();
  }

} // namespace python_webrtc
