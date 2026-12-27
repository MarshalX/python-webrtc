//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <memory>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <variant>
#include <vector>

#include <pc/session_description.h>

#include "../../utils/libwebrtc_thread.h"
#include "../peer_connection_factory.h"
#include "sdp.h"

namespace python_webrtc {

  namespace {

    std::string midAtIndex(const webrtc::SessionDescriptionInterface *description, int mLineIndex) {
      const auto &contents =
          description != nullptr ? description->description()->contents() : std::vector<webrtc::ContentInfo>();
      return mLineIndex >= 0 && static_cast<size_t>(mLineIndex) < contents.size() ? contents[mLineIndex].mid() : "";
    }

  } // namespace

  std::optional<bool> RTCPeerConnection::GetCanTrickleIceCandidates() {
    auto pc = connection();
    return pc ? pc->can_trickle_ice_candidates() : std::nullopt;
  }

  bool RTCPeerConnection::HasRemoteDescription() const {
    return _remoteDescribed;
  }

  template <typename... Args>
  void RTCPeerConnection::EmitGathering(const char *name, const Args &...args) {
    _heldGathering.Emit([this, name, args...]() { Emit(name, args...); });
  }

  void RTCPeerConnection::OnIceGatheringChange(IceGatheringState newState) {
    AssertRunsOn(_factory->signalingThread());
    _surfacedIceGatheringState.KeepShowing(IsBound(), _lastIceGatheringState);
    _lastIceGatheringState = newState;
    if (newState != IceGatheringState::kIceGatheringComplete) {
      EmitGathering("icegatheringstatechange", newState);
      return;
    }

    // spec: every transport ends its candidates with an empty one
    auto pc = connection();
    for (auto &candidate : endOfCandidatesPerTransport(pc ? pc->local_description() : nullptr)) {
      EmitGathering("icecandidate", candidate);
    }
    // spec: then the ICE transports and the connection complete, and the candidates end, in a single task
    std::vector<std::shared_ptr<RTCIceTransport>> iceTransports;
    for (const auto &iceTransport : WrappedIceTransports()) {
      if (iceTransport->IsHeld()) {
        iceTransport->EmitGatheringComplete();
      } else {
        iceTransports.push_back(iceTransport);
      }
    }
    EmitGathering("_gatheringcomplete", iceTransports, newState);
  }

  void RTCPeerConnection::OnIceCandidate(const webrtc::IceCandidateInterface *candidate) {
    AssertRunsOn(_factory->signalingThread());
    // libwebrtc: the candidate is only valid during the call
    if (candidate != nullptr) {
      const IceCandidateInit init(*candidate);
      if (auto iceTransport = IceTransportByMid(candidate->sdp_mid())) {
        iceTransport->AddLocalCandidate(init);
      }
      EmitGathering("icecandidate", init);
    }
  }

  void RTCPeerConnection::OnIceCandidateError(const std::string &address, int port, const std::string &url,
                                              int errorCode, const std::string &errorText) {
    AssertRunsOn(_factory->signalingThread());
    Emit("icecandidateerror", address, port, url, errorCode, errorText);
  }

  void RTCPeerConnection::RecordRemoteCandidate(const IceCandidateInit &candidate) {
    auto mid = candidate.sdpMid;
    auto pc = connection();
    if (mid.empty() && pc) {
      mid = BlockingCallOn(_factory->signalingThread(),
                           [&]() { return midAtIndex(pc->remote_description(), candidate.sdpMLineIndex); });
    }
    if (auto iceTransport = IceTransportByMid(mid)) {
      iceTransport->AddRemoteCandidate(candidate);
    }
  }

  void RTCPeerConnection::RecordRemoteDescriptionCandidates() {
    auto pc = connection();
    const auto *description = pc ? pc->remote_description() : nullptr;
    if (description == nullptr) {
      return;
    }
    const auto &contents = description->description()->contents();
    for (size_t index = 0; index < contents.size(); ++index) {
      auto iceTransport = IceTransportByMid(contents[index].mid());
      const auto *candidates = description->candidates(index);
      if (!iceTransport || (candidates == nullptr)) {
        continue;
      }
      for (const auto &candidate : candidates->candidates()) {
        iceTransport->AddRemoteCandidate(IceCandidateInit(*candidate));
      }
    }
  }

  void RTCPeerConnection::AddIceCandidate(std::shared_ptr<Mailbox> mailbox, uint64_t token,
                                          const std::string &candidate, CandidateSection section) {
    Completion completion(std::move(mailbox), token);
    if (!connection()) {
      completion.Fail(RTCCallbackException(closedError("addIceCandidate")));
      return;
    }
    if (!_remoteDescribed) {
      completion.Fail(RTCCallbackException(noRemoteDescriptionError()));
      return;
    }

    std::optional<ParsedCandidate> parsed;
    if (!candidate.empty()) {
      parsed = parseCandidate(candidate, section.sdpMid.value_or(""), section.sdpMLineIndex.value_or(0));
    }

    _factory->signalingThread()->PostTask([weak = weak_from_this(), completion = std::move(completion),
                                           parsed = std::move(parsed), section = std::move(section)]() mutable {
      if (auto self = weak.lock()) {
        AssertRunsOn(self->_factory->signalingThread());
        self->ApplyIceCandidate(completion, std::move(parsed), section);
      }
    });
  }

  void RTCPeerConnection::ApplyIceCandidate(const Completion &completion, std::optional<ParsedCandidate> parsed,
                                            const CandidateSection &section) {
    auto pc = connection();
    if (!pc) {
      completion.Fail(RTCCallbackException(closedError("addIceCandidate")));
      return;
    }

    const auto *remote = pc->remote_description();
    auto mids = midsOfCandidate(remote, section);
    if (!mids.ok()) {
      completion.Fail(RTCCallbackException(mids.MoveError()));
      return;
    }

    const bool endOfCandidates = !parsed;
    if (endOfCandidates) {
      _remoteEndOfCandidates.Add(remote, mids.value());
      OutdateDescriptions();
      completion.Succeed();
      return;
    }
    if (const auto *error = std::get_if<RTCCallbackException>(&*parsed)) {
      completion.Fail(*error);
      return;
    }

    AddParsedCandidate(*pc, std::get<std::unique_ptr<webrtc::IceCandidate>>(std::move(*parsed)), completion);
  }

  void RTCPeerConnection::AddParsedCandidate(webrtc::PeerConnectionInterface &pc,
                                             std::unique_ptr<webrtc::IceCandidate> candidate,
                                             const Completion &completion) {
    if (isBlockedCandidate(candidate->candidate())) {
      completion.Succeed();
      return;
    }

    auto added = std::make_shared<IceCandidateInit>(*candidate);
    auto complete = [weak = weak_from_this(), completion, added](webrtc::RTCError error) {
      if (error.ok()) {
        if (auto self = weak.lock()) {
          AssertRunsOn(self->_factory->signalingThread());
          self->RecordRemoteCandidate(*added);
          self->OutdateDescriptions();
        }
        completion.Succeed();
      } else {
        completion.Fail(RTCCallbackException(std::move(error)));
      }
    };
    pc.AddIceCandidate(std::move(candidate), std::move(complete));
  }

} // namespace python_webrtc
