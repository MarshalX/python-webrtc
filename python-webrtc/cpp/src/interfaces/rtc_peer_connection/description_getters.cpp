//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <memory>
#include <optional>
#include <tuple>
#include <utility>
#include <vector>

#include "../../utils/libwebrtc_thread.h"
#include "../peer_connection_factory.h"
#include "sdp.h"

namespace python_webrtc {

  namespace {

    std::vector<const webrtc::SessionDescriptionInterface *>
    liveDescriptions(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
      return {pc->current_local_description(), pc->current_remote_description(), pc->pending_local_description(),
              pc->pending_remote_description()};
    }

  } // namespace

  DescriptionViews::View
  RTCPeerConnection::ReadDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                     DescriptionKind kind) {
    DescriptionViews::View view;
    switch (kind) {
    case DescriptionKind::kLocal:
      view.description = pc->local_description();
      break;
    case DescriptionKind::kRemote:
      view.description = pc->remote_description();
      break;
    case DescriptionKind::kCurrentLocal:
      view.description = pc->current_local_description();
      break;
    case DescriptionKind::kCurrentRemote:
      view.description = pc->current_remote_description();
      break;
    case DescriptionKind::kPendingLocal:
      view.description = pc->pending_local_description();
      break;
    case DescriptionKind::kPendingRemote:
      view.description = pc->pending_remote_description();
      break;
    }
    if (view.description == nullptr) {
      return view;
    }
    auto &init = view.init.emplace(RTCSessionDescriptionInit::Wrap(view.description));
    const bool local = kind == DescriptionKind::kLocal || kind == DescriptionKind::kCurrentLocal ||
                       kind == DescriptionKind::kPendingLocal;
    if (local && pc->ice_gathering_state() == IceGatheringState::kIceGatheringComplete) {
      init.sdp = addEndOfCandidates(init.sdp);
    } else if (!local && view.description == pc->remote_description()) {
      const auto endedMids = _remoteEndOfCandidates.MidsOf(view.description);
      if (!endedMids.empty()) {
        init.sdp = addEndOfCandidates(init.sdp, &endedMids);
      }
    }
    return view;
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetDescription(DescriptionKind kind) {
    auto pc = openOrClosedConnection();
    if (!pc) {
      return nullptr;
    }

    const bool bound = IsBound();
    const auto mailbox = MailboxId();
    auto found = bound ? _descriptionViews.Find(kind, mailbox) : DescriptionViews::Found();
    if (!found.read) {
      auto read = BlockingCallOn(_factory->signalingThread(), [&]() RTC_RUN_ON(_factory->signalingThread()) {
        return DescriptionViews::Read{.view = ReadDescription(pc, kind), .live = liveDescriptions(pc)};
      });
      if (bound) {
        _descriptionViews.Cache(kind, {.mailbox = mailbox, .generation = found.generation, .read = read});
      }
      found.read = std::move(read);
    }
    return _descriptionViews.WrapperOf(kind, *found.read, found.shown || !IsBound());
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetLocalDescription() {
    return GetDescription(DescriptionKind::kLocal);
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetRemoteDescription() {
    return GetDescription(DescriptionKind::kRemote);
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetCurrentLocalDescription() {
    return GetDescription(DescriptionKind::kCurrentLocal);
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetCurrentRemoteDescription() {
    return GetDescription(DescriptionKind::kCurrentRemote);
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetPendingLocalDescription() {
    return GetDescription(DescriptionKind::kPendingLocal);
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetPendingRemoteDescription() {
    return GetDescription(DescriptionKind::kPendingRemote);
  }

  uint64_t RTCPeerConnection::SnapshotDescriptions() {
    auto pc = connection();
    if (!pc) {
      return 0;
    }
    if (!IsBound()) {
      _descriptionViews.ShowLiveState();
      return 0;
    }
    DescriptionViews::Snapshot snapshot;
    for (auto kind : {DescriptionKind::kCurrentLocal, DescriptionKind::kCurrentRemote, DescriptionKind::kPendingLocal,
                      DescriptionKind::kPendingRemote}) {
      snapshot.Of(kind) = ReadDescription(pc, kind);
      snapshot.live.push_back(snapshot.Of(kind).description);
    }
    // spec: the pending description if there's one, else the current one
    for (auto [kind, pending, current] :
         {std::tuple(DescriptionKind::kLocal, DescriptionKind::kPendingLocal, DescriptionKind::kCurrentLocal),
          std::tuple(DescriptionKind::kRemote, DescriptionKind::kPendingRemote, DescriptionKind::kCurrentRemote)}) {
      snapshot.Of(kind) = snapshot.Of(pending).description != nullptr ? snapshot.Of(pending) : snapshot.Of(current);
    }
    for (const auto &transceiver : pc->GetTransceivers()) {
      snapshot.transceivers.push_back({.sender = RTCRtpSender::registry().GetOrCreate(_factory, transceiver->sender()),
                                       .state = TransceiverState::Of(*transceiver)});
    }
    return _descriptionViews.Keep(std::move(snapshot));
  }

  void RTCPeerConnection::ShowDescriptionsOf(std::optional<uint64_t> eventSnapshot) {
    _descriptionViews.Show(eventSnapshot);
  }

  void RTCPeerConnection::OutdateDescriptions() {
    _descriptionViews.Outdate();
  }

} // namespace python_webrtc
