//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <algorithm>
#include <utility>

#include <pc/session_description.h>

#include "../peer_connection_factory.h"
#include "sdp.h"

namespace python_webrtc {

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
    _surfacedIceGatheringState.Changed(IsBound(), _lastIceGatheringState);
    _lastIceGatheringState = newState;
    if (newState != IceGatheringState::kIceGatheringComplete) {
      EmitGathering("icegatheringstatechange", newState);
      return;
    }

    // every transport ends its candidates with an empty one
    auto pc = connection();
    for (auto &candidate : endOfCandidates(pc ? pc->local_description() : nullptr)) {
      EmitGathering("icecandidate", candidate);
    }
    // then, in a single task, the ICE transports and the connection complete, and the candidates end
    std::vector<std::shared_ptr<RTCIceTransport>> iceTransports;
    for (const auto &iceTransport : IceTransports()) {
      if (iceTransport->IsHeld()) {
        // an operation holds its events: its completion waits along with them
        iceTransport->EmitGatheringComplete();
      } else {
        iceTransports.push_back(iceTransport);
      }
    }
    EmitGathering("_gatheringcomplete", iceTransports, newState);
  }

  void RTCPeerConnection::OnIceCandidate(const webrtc::IceCandidateInterface *candidate) {
    // the candidate is only valid during the call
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
    Emit("icecandidateerror", address, port, url, errorCode, errorText);
  }

  namespace {

    using DtlsTransport = webrtc::scoped_refptr<webrtc::DtlsTransportInterface>;
    using Transceivers = std::vector<webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>>;

    std::vector<DtlsTransport> dtlsTransports(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                              const DtlsTransport &sctp) {
      std::vector<DtlsTransport> transports;
      for (const auto &transceiver : pc->GetTransceivers()) {
        transports.push_back(transceiver->sender()->dtls_transport());
        transports.push_back(transceiver->receiver()->dtls_transport());
      }
      transports.push_back(sctp);
      std::erase(transports, nullptr);
      return transports;
    }

    DtlsTransport dtlsTransportOf(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                  const Transceivers &transceivers, const DtlsTransport &sctp,
                                  const webrtc::ContentInfo &content) {
      if (content.rejected) {
        return nullptr;
      }
      DtlsTransport known;
      if (content.type == webrtc::MediaProtocolType::kSctp) {
        known = sctp;
      } else if (auto transceiver = std::ranges::find_if(
                     transceivers, [&](const auto &candidate) { return candidate->mid() == content.mid(); });
                 transceiver != transceivers.end()) {
        if ((*transceiver)->stopped()) {
          return nullptr;
        }
        known = (*transceiver)->sender()->dtls_transport();
      }
      // no transceiver, or a rollback took its transport: the lookup waits for the network thread
      return known ? known : pc->LookupDtlsTransportByMid(content.mid());
    }

    std::map<std::string, std::shared_ptr<RTCIceTransport>>
    iceTransportsByMid(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc, const DtlsTransport &sctp) {
      std::map<std::string, std::shared_ptr<RTCIceTransport>> byMid;
      auto transceivers = pc->GetTransceivers();
      for (const auto *description : {pc->local_description(), pc->remote_description()}) {
        if (description == nullptr) {
          continue;
        }
        for (const auto &content : description->description()->contents()) {
          if (byMid.contains(content.mid())) {
            continue;
          }
          auto dtls = dtlsTransportOf(pc, transceivers, sctp, content);
          if (auto wrapper = dtls ? RTCDtlsTransport::registry().Find(dtls.get()) : nullptr) {
            byMid.emplace(content.mid(), wrapper->GetIceTransport());
          }
        }
      }
      return byMid;
    }

    std::vector<std::shared_ptr<RTCIceTransport>>
    iceTransportsOf(const std::vector<std::shared_ptr<RTCDtlsTransport>> &dtlsTransports) {
      std::vector<std::shared_ptr<RTCIceTransport>> iceTransports;
      for (const auto &dtls : dtlsTransports) {
        auto ice = dtls ? dtls->GetIceTransport() : nullptr;
        if (ice && std::ranges::find(iceTransports, ice) == iceTransports.end()) {
          iceTransports.push_back(std::move(ice));
        }
      }
      return iceTransports;
    }

  } // namespace

  RTCPeerConnection::SctpTransports
  RTCPeerConnection::SctpTransportsOf(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
    SctpTransports transports;
    if (!pc) {
      return transports;
    }
    // the connection's getter waits for the network thread too, where the transport is read
    BlockingCallOn(_factory->workerThread(), [&]() {
      transports.sctp = pc->GetSctpTransport();
      transports.dtls = transports.sctp ? transports.sctp->dtls_transport() : nullptr;
    });
    return transports;
  }

  std::vector<std::shared_ptr<RTCIceTransport>> RTCPeerConnection::IceTransports() {
    auto pc = connection();
    if (!pc) {
      return {};
    }
    auto sctp = SctpTransportsOf(pc).dtls;
    auto transports = BlockingCallOn(_factory->signalingThread(), [&]() { return dtlsTransports(pc, sctp); });
    std::vector<std::shared_ptr<RTCDtlsTransport>> wrappers;
    wrappers.reserve(transports.size());
    for (const auto &transport : transports) {
      wrappers.push_back(RTCDtlsTransport::registry().Find(transport.get()));
    }
    return iceTransportsOf(wrappers);
  }

  std::shared_ptr<RTCIceTransport> RTCPeerConnection::IceTransportByMid(const std::string &mid) {
    {
      const TrackedLock lock(_wrappersMutex);
      if (auto it = _iceTransportsByMid.find(mid); it != _iceTransportsByMid.end()) {
        return it->second;
      }
    }
    auto pc = connection();
    auto dtls = pc && !mid.empty() ? pc->LookupDtlsTransportByMid(mid) : nullptr;
    auto wrapper = dtls ? RTCDtlsTransport::registry().Find(dtls.get()) : nullptr;
    return wrapper ? wrapper->GetIceTransport() : nullptr;
  }

  std::vector<std::shared_ptr<RTCIceTransport>> RTCPeerConnection::WrapTransports(const SctpTransports &sctp) {
    std::vector<std::shared_ptr<RTCIceTransport>> created;
    auto pc = connection();
    if (!pc) {
      return created;
    }
    std::vector<std::shared_ptr<RTCDtlsTransport>> wrappers;
    for (const auto &transport : dtlsTransports(pc, sctp.dtls)) {
      const bool existed = RTCDtlsTransport::registry().Find(transport.get()) != nullptr;
      auto wrapper = RTCDtlsTransport::registry().GetOrCreate(_factory, transport);
      Adopt(wrapper);
      if (std::ranges::find(wrappers, wrapper) == wrappers.end()) {
        if (!existed) {
          created.push_back(wrapper->GetIceTransport());
        }
        wrappers.push_back(std::move(wrapper));
      }
    }
    // unused since the last stable state
    std::vector<std::weak_ptr<RTCDtlsTransport>> dropped;
    if (pc->signaling_state() == SignalingState::kStable) {
      for (const auto &transport : _negotiatedTransports) {
        auto wrapper = transport.lock();
        if (wrapper && std::ranges::find(wrappers, wrapper) == wrappers.end()) {
          dropped.emplace_back(wrapper);
        }
      }
      _negotiatedTransports.assign(wrappers.begin(), wrappers.end());
    }
    auto byMid = iceTransportsByMid(pc, sctp.dtls);
    RecordIceParameters(byMid);
    {
      const TrackedLock lock(_wrappersMutex);
      std::swap(_dtlsTransports, wrappers);
      std::swap(_iceTransportsByMid, byMid);
    }
    _factory->workerThread()->PostTask([weak = weak_from_this(), dropped = std::move(dropped)]() {
      for (const auto &transport : dropped) {
        // otherwise closing DTLS closes ICE
        auto dtls = transport.lock();
        if (dtls && dtls->GetCurrentState() == webrtc::DtlsTransportState::kClosed) {
          dtls->GetIceTransport()->OnDropped();
        }
      }
      if (auto self = weak.lock()) {
        self->EmitIceConnectionState();
      }
    });
    // wrappers of transports that are gone are released here, out of the lock
    return created;
  }

  void RTCPeerConnection::UnbindTransports(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
    if (!pc) {
      return;
    }

    auto sctpTransports = SctpTransportsOf(pc);
    auto transports =
        BlockingCallOn(_factory->signalingThread(), [&]() { return dtlsTransports(pc, sctpTransports.dtls); });

    if (auto sctp = sctpTransports.sctp ? RTCSctpTransport::registry().Find(sctpTransports.sctp.get()) : nullptr) {
      sctp->OnPeerConnectionClosed();
    }
    for (const auto &transport : transports) {
      if (auto dtls = RTCDtlsTransport::registry().Find(transport.get())) {
        dtls->OnPeerConnectionClosed();
        dtls->GetIceTransport()->OnPeerConnectionClosed();
      }
    }
  }

  void RTCPeerConnection::MarkIceRolesKnown() {
    auto pc = connection();
    if (!pc) {
      return;
    }
    auto state = pc->signaling_state();
    if (state == SignalingState::kStable || state == SignalingState::kHaveLocalPrAnswer ||
        state == SignalingState::kHaveRemotePrAnswer) {
      std::vector<std::shared_ptr<RTCDtlsTransport>> wrapped;
      {
        const TrackedLock lock(_wrappersMutex);
        wrapped = _dtlsTransports;
      }
      for (const auto &iceTransport : iceTransportsOf(wrapped)) {
        iceTransport->SetRoleKnown();
      }
    }
  }

  void RTCPeerConnection::RecordRemoteCandidate(const IceCandidateInit &candidate) {
    auto mid = candidate.sdpMid;
    auto pc = connection();
    if (mid.empty() && pc) {
      // signaled by the index of its media section
      BlockingCallOn(_factory->signalingThread(), [&]() {
        const auto *description = pc->remote_description();
        const auto &contents =
            description ? description->description()->contents() : std::vector<webrtc::ContentInfo>();
        if (candidate.sdpMLineIndex >= 0 && static_cast<size_t>(candidate.sdpMLineIndex) < contents.size()) {
          mid = contents[candidate.sdpMLineIndex].mid();
        }
      });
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

  void RTCPeerConnection::RecordIceParameters(
      const std::map<std::string, std::shared_ptr<RTCIceTransport>> &iceTransportsByMid) {
    auto pc = connection();
    if (!pc) {
      return;
    }
    std::vector<std::shared_ptr<RTCDtlsTransport>> previous;
    {
      const TrackedLock lock(_wrappersMutex);
      previous = _dtlsTransports;
    }

    const auto record = [&](const webrtc::SessionDescriptionInterface *description, auto set) {
      if (description == nullptr) {
        for (const auto &iceTransport : iceTransportsOf(previous)) {
          (iceTransport.get()->*set)(std::nullopt);
        }
        return;
      }
      for (const auto &content : description->description()->contents()) {
        const auto *info = description->description()->GetTransportInfoByName(content.mid());
        auto it = iceTransportsByMid.find(content.mid());
        if (!content.rejected && info != nullptr && it != iceTransportsByMid.end() &&
            it->second->IsNamedAfter(content.mid())) {
          (it->second.get()->*set)(std::pair(info->description.ice_ufrag, info->description.ice_pwd));
        }
      }
    };
    record(pc->local_description(), &RTCIceTransport::SetLocalParameters);
    record(pc->remote_description(), &RTCIceTransport::SetRemoteParameters);
  }

  void RTCPeerConnection::RecordIceParametersAfterRollback() {
    if (auto pc = connection()) {
      RecordIceParameters(iceTransportsByMid(pc, SctpTransportsOf(pc).dtls));
    }
  }

  void RTCPeerConnection::OnIceSelectedCandidatePairChanged(const webrtc::CandidatePairChangeEvent & /*unused*/) {
    // the event doesn't tell which transport changed, the ICE transports that Python has check themselves
    for (const auto &ice : IceTransports()) {
      ice->CheckSelectedCandidatePair();
    }
  }

  void RTCPeerConnection::AddIceCandidate(std::shared_ptr<Mailbox> mailbox, uint64_t token,
                                          const std::string &candidate, const std::optional<std::string> &sdpMid,
                                          std::optional<int> sdpMLineIndex,
                                          const std::optional<std::string> &usernameFragment) {
    Completion completion(std::move(mailbox), token);
    if (!connection()) {
      completion.Fail(RTCCallbackException(closedError("addIceCandidate")));
      return;
    }
    if (!_remoteDescribed) {
      std::set<std::string> mids;
      if (auto error = candidateSections(nullptr, sdpMid, sdpMLineIndex, usernameFragment, mids)) {
        completion.Fail(*error);
      }
      return;
    }

    std::unique_ptr<webrtc::IceCandidate> iceCandidate;
    std::optional<RTCCallbackException> error;
    if (!candidate.empty()) {
      webrtc::SdpParseError parseError;
      iceCandidate =
          webrtc::IceCandidate::Create(sdpMid.value_or(""), sdpMLineIndex.value_or(0), candidate, &parseError);
      if (!iceCandidate) {
        error = RTCCallbackException(webrtc::RTCErrorType::UNSUPPORTED_OPERATION,
                                     "Failed to parse the ICE candidate: " + parseError.description);
      }
    }

    _factory->signalingThread()->PostTask([weak = weak_from_this(), completion = std::move(completion),
                                           iceCandidate = std::move(iceCandidate), error = std::move(error), sdpMid,
                                           sdpMLineIndex, usernameFragment]() mutable {
      if (auto self = weak.lock()) {
        self->ApplyIceCandidate(std::move(completion), std::move(iceCandidate), error, sdpMid, sdpMLineIndex,
                                usernameFragment);
      }
    });
  }

  void RTCPeerConnection::ApplyIceCandidate(Completion completion, std::unique_ptr<webrtc::IceCandidate> candidate,
                                            const std::optional<RTCCallbackException> &error,
                                            const std::optional<std::string> &sdpMid, std::optional<int> sdpMLineIndex,
                                            const std::optional<std::string> &usernameFragment) {
    auto pc = connection();
    if (!pc) {
      completion.Fail(RTCCallbackException(closedError("addIceCandidate")));
      return;
    }

    std::set<std::string> mids;
    const auto *remote = pc->remote_description();
    if (auto sectionError = candidateSections(remote, sdpMid, sdpMLineIndex, usernameFragment, mids)) {
      completion.Fail(*sectionError);
      return;
    }

    if (!candidate && !error) {
      // the end of candidates, which libwebrtc doesn't take: the remote description shows it
      {
        const std::scoped_lock lock(_remoteEndOfCandidatesMutex);
        if (_remoteEndOfCandidatesDescription != remote) {
          _remoteEndOfCandidates.clear();
          _remoteEndOfCandidatesDescription = remote;
        }
        _remoteEndOfCandidates.insert(mids.begin(), mids.end());
      }
      RefreshDescriptions();
      completion.Succeed();
      return;
    }
    if (error) {
      completion.Fail(*error);
      return;
    }

    if (isBlockedCandidate(candidate->candidate())) {
      completion.Succeed();
      return;
    }

    auto added = std::make_shared<IceCandidateInit>(*candidate);
    // libwebrtc copies the callback
    auto shared = std::make_shared<Completion>(std::move(completion));
    auto complete = [weak = weak_from_this(), shared, added](webrtc::RTCError error) {
      if (error.ok()) {
        // the remote description has the candidate now
        if (auto self = weak.lock()) {
          self->RecordRemoteCandidate(*added);
          self->RefreshDescriptions();
        }
        shared->Succeed();
      } else {
        shared->Fail(RTCCallbackException(std::move(error)));
      }
    };
    pc->AddIceCandidate(std::move(candidate), complete);
  }

} // namespace python_webrtc
