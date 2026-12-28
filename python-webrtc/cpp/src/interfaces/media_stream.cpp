//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "media_stream.h"

#include <algorithm>
#include <utility>

#include <rtc_base/crypto_random.h>

#include "../utils/fork.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"

namespace python_webrtc {

  MediaStream::MediaStream(std::shared_ptr<PeerConnectionFactory> factory,
                           webrtc::scoped_refptr<webrtc::MediaStreamInterface> stream)
      : _factory(std::move(factory)), _stream(std::move(stream)) {
    BlockingCallOn(_factory->signalingThread(),
                   [this]() RTC_RUN_ON(_factory->signalingThread()) { _known = TracksOnSignalingThread(); });
    _factory->signalingThread()->PostTask(Guard([this]() { _stream->RegisterObserver(this); }));
  }

  MediaStream::~MediaStream() {
    BlockingCallOn(_factory->signalingThread(), [this]() { _stream->UnregisterObserver(this); });
  }

  void MediaStream::OnChanged() {
    AssertRunsOn(_factory->signalingThread());
    const Tracks previous = std::exchange(_known, TracksOnSignalingThread());
    for (const auto &track : previous) {
      if (std::ranges::find(_known, track) == _known.end()) {
        Emit("removetrack", MediaStreamTrack::registry().GetOrCreate(_factory, track));
      }
    }
    for (const auto &track : _known) {
      if (std::ranges::find(previous, track) == previous.end()) {
        Emit("addtrack", MediaStreamTrack::registry().GetOrCreate(_factory, track));
      }
    }
  }

  MediaStream::Tracks MediaStream::tracks() {
    return BlockingCallOn(_factory->signalingThread(), [this]() RTC_RUN_ON(_factory->signalingThread()) {
      auto tracks = TracksOnSignalingThread();
      tracks.insert(tracks.end(), _refusedForSharedId.begin(), _refusedForSharedId.end());
      return tracks;
    });
  }

  MediaStream::Tracks MediaStream::TracksOnSignalingThread() {
    Tracks tracks;
    for (const auto &track : _stream->GetAudioTracks()) {
      tracks.emplace_back(track);
    }
    for (const auto &track : _stream->GetVideoTracks()) {
      tracks.emplace_back(track);
    }
    return tracks;
  }

  std::vector<std::shared_ptr<MediaStreamTrack>> MediaStream::WrapTracks() {
    std::vector<std::shared_ptr<MediaStreamTrack>> tracks;
    for (const auto &track : this->tracks()) {
      tracks.push_back(MediaStreamTrack::registry().GetOrCreate(_factory, track));
    }
    return tracks;
  }

  webrtc::scoped_refptr<webrtc::MediaStreamInterface> MediaStream::stream() {
    return _stream;
  }

  void MediaStream::Init(pybind11::module &m) {
    DefineBinding(pybind11::class_<MediaStream, Binding, std::shared_ptr<MediaStream>>(m, "MediaStream"))
        .def_property_readonly("_id", &MediaStream::Id)
        .def_property_readonly("id", nogil_fn(&MediaStream::GetId))
        .def_property_readonly("active", nogil_fn(&MediaStream::GetActive))
        .def("getTracks", &MediaStream::GetTracks, nogil())
        .def("getTrackById", &MediaStream::GetTrackById, nogil(), pybind11::arg("id"))
        .def("addTrack", &MediaStream::AddTrack, nogil(), pybind11::arg("track"))
        .def("removeTrack", &MediaStream::RemoveTrack, nogil(), pybind11::arg("track"))
        .def_static("create", &MediaStream::Create, nogil(), pybind11::arg("tracks"));
  }

  std::string MediaStream::GetId() {
    return _stream->id();
  }

  bool MediaStream::GetActive() {
    auto active = false;

    for (const auto &track : WrapTracks()) {
      active = active || track->active();
    }

    return active;
  }

  std::vector<std::shared_ptr<MediaStreamTrack>> MediaStream::GetTracks() {
    return WrapTracks();
  }

  std::optional<std::shared_ptr<MediaStreamTrack>> MediaStream::GetTrackById(const std::string &id) {
    for (const auto &track : GetTracks()) {
      if (track->GetId() == id) {
        return track;
      }
    }
    return {};
  }

  void MediaStream::AddTrack(const std::shared_ptr<MediaStreamTrack> &mediaStreamTrack) {
    BlockingCallOn(_factory->signalingThread(), [&]() RTC_RUN_ON(_factory->signalingThread()) {
      const auto track = mediaStreamTrack->track();
      if (std::ranges::find(_known, track) != _known.end() ||
          std::ranges::find(_refusedForSharedId, track) != _refusedForSharedId.end()) {
        return;
      }
      // spec: a change made by the application fires no event, so OnChanged() has to know the track already
      _known.push_back(track);
      const bool audio = track->kind() == webrtc::MediaStreamTrackInterface::kAudioKind;
      const bool added =
          audio ? _stream->AddTrack(static_cast<webrtc::scoped_refptr<webrtc::AudioTrackInterface>>(*mediaStreamTrack))
                : _stream->AddTrack(static_cast<webrtc::scoped_refptr<webrtc::VideoTrackInterface>>(*mediaStreamTrack));
      if (!added) {
        std::erase(_known, track);
        _refusedForSharedId.push_back(track);
      }
    });
  }

  void MediaStream::RemoveTrack(MediaStreamTrack &mediaStreamTrack) {
    BlockingCallOn(_factory->signalingThread(), [&]() RTC_RUN_ON(_factory->signalingThread()) {
      const auto track = mediaStreamTrack.track();
      // libwebrtc: it removes by id, so only a track it holds is passed on
      if (std::erase(_refusedForSharedId, track) > 0 || std::erase(_known, track) == 0) {
        return;
      }
      if (track->kind() == webrtc::MediaStreamTrackInterface::kAudioKind) {
        _stream->RemoveTrack(static_cast<webrtc::scoped_refptr<webrtc::AudioTrackInterface>>(mediaStreamTrack));
      } else {
        _stream->RemoveTrack(static_cast<webrtc::scoped_refptr<webrtc::VideoTrackInterface>>(mediaStreamTrack));
      }
    });
  }

  std::shared_ptr<MediaStream> MediaStream::Create(const std::vector<std::shared_ptr<MediaStreamTrack>> &tracks) {
    auto factory = PeerConnectionFactory::GetOrCreateDefault();
    auto stream = MediaStream::registry().GetOrCreate(
        factory, factory->factory()->CreateLocalMediaStream(webrtc::CreateRandomUuid()));
    for (const auto &track : tracks) {
      stream->AddTrack(track);
    }
    return stream;
  }

  Registry<MediaStream, webrtc::MediaStreamInterface> &MediaStream::registry() {
    static ForkLocal<Registry<MediaStream, webrtc::MediaStreamInterface>> registry;
    return registry.Get();
  }

} // namespace python_webrtc
