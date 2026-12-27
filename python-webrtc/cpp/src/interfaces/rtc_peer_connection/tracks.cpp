//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <algorithm>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <pc/session_description.h>

#include "../../media/relayed_video_track.h"
#include "../../utils/libwebrtc_thread.h"
#include "../peer_connection_factory.h"

namespace python_webrtc {

  namespace {

    bool RelaysTrack(webrtc::PeerConnectionInterface &pc, const webrtc::MediaStreamTrackInterface *track) {
      return std::ranges::any_of(pc.GetSenders(), [track](const auto &sender) {
        const auto *relayed = dynamic_cast<const RelayedVideoTrack *>(sender->track().get());
        return relayed != nullptr && relayed->track().get() == track;
      });
    }

  } // namespace

  std::shared_ptr<RTCRtpSender> RTCPeerConnection::AddTrack(MediaStreamTrack &mediaStreamTrack,
                                                            const std::vector<MediaStream *> &mediaStreams) {
    auto pc = connection();
    if (!pc) {
      throw RTCException(closedError("addTrack"));
    }

    std::vector<std::string> streamIds;
    streamIds.reserve(mediaStreams.size());
    for (const auto &stream : mediaStreams) {
      streamIds.emplace_back(stream->stream()->id());
    }

    auto track = mediaStreamTrack.track();
    auto sent = mediaStreamTrack.SentTrack();
    if (sent != track && RelaysTrack(*pc, track.get())) {
      throw RTCException(webrtc::RTCErrorType::INVALID_PARAMETER, "Sender already exists for track " + track->id());
    }
    auto result = pc->AddTrack(sent, streamIds);
    if (!result.ok()) {
      throw RTCException(result.error());
    }

    auto sender = Wrap<RTCRtpSender>(result.value());
    sender->SetKnownTrack(mediaStreamTrack.shared_from_this());
    return sender;
  }

  std::shared_ptr<RTCRtpSender>
  RTCPeerConnection::AddTrack(MediaStreamTrack &mediaStreamTrack,
                              std::optional<std::reference_wrapper<MediaStream>> mediaStream) {
    std::vector<MediaStream *> mediaStreams;
    if (mediaStream) {
      mediaStreams.push_back(&mediaStream->get());
    }
    return AddTrack(mediaStreamTrack, mediaStreams);
  }

  void RTCPeerConnection::RemoveTrack(RTCRtpSender &sender) {
    auto pc = connection();
    if (!pc) {
      throw RTCException(closedError("removeTrack"));
    }

    if (sender.GetConnection().get() != this) {
      throw RTCException(webrtc::RTCErrorType::INVALID_PARAMETER,
                         "The sender was not created by this RTCPeerConnection");
    }

    auto transceivers = pc->GetTransceivers();
    auto transceiver = std::ranges::find_if(
        transceivers, [&](const auto &candidate) { return candidate->sender() == sender.sender(); });
    const bool stopped = transceiver != transceivers.end() && ((*transceiver)->stopping() || (*transceiver)->stopped());
    if (stopped) {
      return;
    }
    auto senders = pc->GetSenders();
    const bool rolledBack = std::ranges::find(senders, sender.sender()) == senders.end();
    if (rolledBack) {
      return;
    }

    auto error = pc->RemoveTrackOrError(sender.sender());
    if (!error.ok()) {
      throw RTCException(error);
    }
    sender.SetKnownTrack(nullptr);
  }

  std::shared_ptr<RTCRtpTransceiver>
  RTCPeerConnection::AddTransceiver(webrtc::MediaType kind,
                                    std::optional<std::reference_wrapper<webrtc::RtpTransceiverInit>> &init) {
    auto pc = connection();
    if (!pc) {
      throw RTCException(closedError("addTransceiver"));
    }
    auto transceiver = AddedTransceiver(init ? pc->AddTransceiver(kind, init->get()) : pc->AddTransceiver(kind));
    transceiver->GetSender()->SetKnownTrack(nullptr);
    return transceiver;
  }

  std::shared_ptr<RTCRtpTransceiver>
  RTCPeerConnection::AddTransceiver(MediaStreamTrack &track,
                                    std::optional<std::reference_wrapper<webrtc::RtpTransceiverInit>> &init) {
    auto pc = connection();
    if (!pc) {
      throw RTCException(closedError("addTransceiver"));
    }
    auto transceiver = AddedTransceiver(init ? pc->AddTransceiver(track.SentTrack(), init->get())
                                             : pc->AddTransceiver(track.SentTrack()));
    transceiver->GetSender()->SetKnownTrack(track.shared_from_this());
    return transceiver;
  }

  std::shared_ptr<RTCRtpTransceiver> RTCPeerConnection::AddedTransceiver(
      webrtc::RTCErrorOr<webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>> result) {
    if (!result.ok()) {
      throw RTCException(result.error());
    }
    return Wrap<RTCRtpTransceiver>(result.value());
  }

  void RTCPeerConnection::OnAddStream(webrtc::scoped_refptr<webrtc::MediaStreamInterface> /*unused*/) {}

  void RTCPeerConnection::OnRemoveStream(webrtc::scoped_refptr<webrtc::MediaStreamInterface> /*unused*/) {}

  void
  RTCPeerConnection::OnAddTrack(webrtc::scoped_refptr<webrtc::RtpReceiverInterface> /*unused*/,
                                const std::vector<webrtc::scoped_refptr<webrtc::MediaStreamInterface>> & /*unused*/) {}

  void RTCPeerConnection::OnTrack(webrtc::scoped_refptr<webrtc::RtpTransceiverInterface> transceiver) {
    AssertRunsOn(_factory->signalingThread());
    // libwebrtc: it reports a track for a rejected media section too
    auto pc = connection();
    const auto *description = pc ? pc->remote_description() : nullptr;
    auto mid = transceiver->mid();
    if ((description != nullptr) && mid) {
      const auto *content = description->description()->GetContentByName(*mid);
      if ((content != nullptr) && content->rejected) {
        return;
      }
    }

    _remoteStreamChanges.TrackFired(transceiver.get());
    if (_deferSignaling) {
      _deferredTracks.push_back(std::move(transceiver));
      return;
    }
    EmitTrack(transceiver);
  }

  void RTCPeerConnection::OnRemoveTrack(webrtc::scoped_refptr<webrtc::RtpReceiverInterface> receiver) {
    AssertRunsOn(_factory->signalingThread());
    // spec: a remote track that isn't negotiated anymore is muted
    if (auto wrapper = RTCRtpReceiver::registry().Find(receiver.get())) {
      wrapper->GetTrack()->SetMuted(true);
    }
  }

  void RTCPeerConnection::EmitTrack(const webrtc::scoped_refptr<webrtc::RtpTransceiverInterface> &transceiver) {
    auto wrapper = Wrap<RTCRtpTransceiver>(transceiver);
    auto receiver = Wrap<RTCRtpReceiver>(transceiver->receiver());
    std::vector<std::shared_ptr<MediaStream>> streams;
    for (const auto &stream : transceiver->receiver()->streams()) {
      auto remote = MediaStream::registry().GetOrCreate(_factory, stream);
      remote->Inherit(*this);
      streams.push_back(std::move(remote));
    }
    Emit("track", wrapper, receiver, streams);
  }

  void RTCPeerConnection::FireRemoteStreamChanges() {
    auto pc = connection();
    const auto *description = pc ? pc->remote_description() : nullptr;
    if (description == nullptr) {
      return;
    }
    for (const auto &transceiver : _remoteStreamChanges.FinishOperation(pc->GetTransceivers(), *description)) {
      EmitTrack(transceiver);
    }
  }

} // namespace python_webrtc
