//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_H_
#define PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_H_

#include <memory>
#include <optional>
#include <string>
#include <unordered_map>
#include <vector>

#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "../utils/binding.h"
#include "../utils/native_object.h"
#include "media_stream_track.h"
#include "peer_connection_factory.h"
#include "registry.h"

namespace python_webrtc {

  class MediaStream : public webrtc::ObserverInterface, public NativeObject<MediaStream>, public Emitter<MediaStream> {
  public:
    static constexpr const char *kName = "MediaStream";

    MediaStream(std::shared_ptr<PeerConnectionFactory> factory,
                webrtc::scoped_refptr<webrtc::MediaStreamInterface> stream);

    ~MediaStream() override;

    MediaStream(const MediaStream &) = delete;
    MediaStream &operator=(const MediaStream &) = delete;

    void OnChanged() override RTC_RUN_ON(_factory->signalingThread());

    static void Init(pybind11::module &m);

    static std::shared_ptr<MediaStream> Create(const std::vector<std::shared_ptr<MediaStreamTrack>> &tracks);

    static Registry<MediaStream, webrtc::MediaStreamInterface> &registry();

    webrtc::scoped_refptr<webrtc::MediaStreamInterface> stream();

    std::string GetId();

    bool GetActive();

    std::vector<std::shared_ptr<MediaStreamTrack>> GetTracks();

    std::optional<std::shared_ptr<MediaStreamTrack>> GetTrackById(const std::string &id);

    void AddTrack(const std::shared_ptr<MediaStreamTrack> &mediaStreamTrack);

    void RemoveTrack(MediaStreamTrack &mediaStreamTrack);

  private:
    using Tracks = std::vector<webrtc::scoped_refptr<webrtc::MediaStreamTrackInterface>>;

    Tracks TracksOnSignalingThread() RTC_RUN_ON(_factory->signalingThread());

    Tracks tracks();

    std::vector<std::shared_ptr<MediaStreamTrack>> WrapTracks();

    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::MediaStreamInterface> _stream;

    // libwebrtc: a stream may drop a track unnoticed, so the known ones are held
    Tracks _known RTC_GUARDED_BY(_factory->signalingThread());
    // libwebrtc: a stream refuses a track with the id of another, which a track and what its receivers get share
    Tracks _refusedForSharedId RTC_GUARDED_BY(_factory->signalingThread());
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_MEDIA_STREAM_H_
