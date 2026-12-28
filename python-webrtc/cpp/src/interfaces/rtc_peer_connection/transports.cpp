//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <algorithm>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <pc/session_description.h>

#include "../../utils/libwebrtc_thread.h"
#include "../peer_connection_factory.h"

namespace python_webrtc {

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
      // libwebrtc: a rollback takes a transceiver's transport, and the lookup waits for the network thread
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

    void closeIceOfClosedDtls(const std::vector<std::weak_ptr<RTCDtlsTransport>> &dropped) {
      for (const auto &transport : dropped) {
        auto dtls = transport.lock();
        const bool willCloseIceOnceClosed = dtls && dtls->GetLiveState() != webrtc::DtlsTransportState::kClosed;
        if (dtls && !willCloseIceOnceClosed) {
          dtls->GetIceTransport()->OnDropped();
        }
      }
    }

  } // namespace

  RTCPeerConnection::SctpTransports
  RTCPeerConnection::SctpTransportsOf(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
    SctpTransports transports;
    if (!pc) {
      return transports;
    }
    // libwebrtc: GetSctpTransport() waits for the network thread too, so that one wait reads both
    BlockingCallOn(_factory->workerThread(), [&]() {
      transports.sctp = pc->GetSctpTransport();
      transports.dtls = transports.sctp ? transports.sctp->dtls_transport() : nullptr;
    });
    return transports;
  }

  std::vector<std::shared_ptr<RTCIceTransport>> RTCPeerConnection::WrappedIceTransports() {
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
    if (auto known = _wrappers.IceTransportByMid(mid)) {
      return known;
    }
    auto pc = connection();
    auto dtls = pc && !mid.empty() ? pc->LookupDtlsTransportByMid(mid) : nullptr;
    auto wrapper = dtls ? RTCDtlsTransport::registry().Find(dtls.get()) : nullptr;
    return wrapper ? wrapper->GetIceTransport() : nullptr;
  }

  std::vector<std::weak_ptr<RTCDtlsTransport>>
  RTCPeerConnection::ReplaceTransportsAtLastStable(const std::vector<std::shared_ptr<RTCDtlsTransport>> &current) {
    std::vector<std::weak_ptr<RTCDtlsTransport>> dropped;
    for (const auto &transport : _transportsAtLastStable) {
      auto wrapper = transport.lock();
      if (wrapper && std::ranges::find(current, wrapper) == current.end()) {
        dropped.emplace_back(wrapper);
      }
    }
    _transportsAtLastStable.assign(current.begin(), current.end());
    return dropped;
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
    auto dropped = pc->signaling_state() == SignalingState::kStable ? ReplaceTransportsAtLastStable(wrappers)
                                                                    : std::vector<std::weak_ptr<RTCDtlsTransport>>();
    auto byMid = iceTransportsByMid(pc, sctp.dtls);
    RecordIceParameters(byMid);
    _wrappers.SetTransports(std::move(wrappers), std::move(byMid));
    _factory->workerThread()->PostTask([weak = weak_from_this(), dropped = std::move(dropped)]() {
      closeIceOfClosedDtls(dropped);
      if (auto self = weak.lock()) {
        AssertRunsOn(self->_factory->workerThread());
        self->EmitIceConnectionState();
      }
    });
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
      for (const auto &iceTransport : iceTransportsOf(_wrappers.GetDtlsTransports())) {
        iceTransport->SetRoleKnown();
      }
    }
  }

  void RTCPeerConnection::RecordIceParameters(
      const std::map<std::string, std::shared_ptr<RTCIceTransport>> &iceTransportsByMid) {
    auto pc = connection();
    if (!pc) {
      return;
    }
    const auto previous = _wrappers.GetDtlsTransports();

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
          (it->second.get()->*set)(
              IceCredentials{.usernameFragment = info->description.ice_ufrag, .password = info->description.ice_pwd});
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
    AssertRunsOn(_factory->signalingThread());
    // libwebrtc: the event doesn't tell which transport changed
    for (const auto &ice : WrappedIceTransports()) {
      ice->EmitSelectedPairIfChanged();
    }
  }

} // namespace python_webrtc
