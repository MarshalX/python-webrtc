//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <memory>
#include <optional>
#include <utility>

#include "../../utils/libwebrtc_thread.h"
#include "../../utils/parking.h"
#include "../peer_connection_factory.h"

namespace python_webrtc {

  RTCPeerConnection::RTCPeerConnection(const std::optional<ConfigurationInit> &init)
      : _factory(PeerConnectionFactory::GetOrCreateDefault()), _configuration(init.value_or(ConfigurationInit())) {
    auto configuration = webrtc::PeerConnectionInterface::RTCConfiguration();
    configuration.sdp_semantics = webrtc::SdpSemantics::kUnifiedPlan;
    configuration = _configuration.AppliedOnTopOf(configuration);
    // libwebrtc: a smoothing queue per video receiver would hold decoded frames back
    configuration.set_prerenderer_smoothing(false);

    webrtc::PeerConnectionDependencies dependencies(this);
    dependencies.allocator = _factory->CreatePortAllocator(configuration, _configuration.tcpListen);

    auto result = _factory->factory()->CreatePeerConnectionOrError(configuration, std::move(dependencies));

    if (!result.ok()) {
      throw RTCException(result.error());
    }
    _openConnection = result.MoveValue();
    // libwebrtc: its own gathering state runs ahead of the events
    _surfacedIceGatheringState.ShowUntilFirstEvent(IceGatheringState::kIceGatheringNew);
  }

  RTCPeerConnection::~RTCPeerConnection() {
    // libwebrtc: a closed connection doesn't call its observer anymore
    Close();

    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> closed;
    {
      const TrackedLock lock(_connectionMutex);
      closed = std::move(_closedConnection);
    }
    closed = nullptr;
  }

  std::optional<std::shared_ptr<RTCPeerConnection>> RTCPeerConnection::ConnectionOf(RTCRtpSender &sender) {
    if (auto connection = sender.GetConnection()) {
      return connection;
    }
    return std::nullopt;
  }

  webrtc::scoped_refptr<webrtc::PeerConnectionInterface> RTCPeerConnection::connection() {
    const TrackedLock lock(_connectionMutex);
    return _openConnection;
  }

  webrtc::scoped_refptr<webrtc::PeerConnectionInterface> RTCPeerConnection::closedConnection() {
    const TrackedLock lock(_connectionMutex);
    return _closedConnection;
  }

  webrtc::scoped_refptr<webrtc::PeerConnectionInterface> RTCPeerConnection::openOrClosedConnection() {
    auto pc = connection();
    return pc ? pc : closedConnection();
  }

  bool RTCPeerConnection::IsClosed() {
    return !connection();
  }

  ConfigurationInit RTCPeerConnection::GetConfiguration() {
    const TrackedLock lock(_connectionMutex);
    return _configuration;
  }

  void RTCPeerConnection::SetConfiguration(const ConfigurationInit &init) {
    auto pc = connection();
    if (!pc) {
      throw RTCException(closedError("setConfiguration"));
    }

    {
      const TrackedLock lock(_connectionMutex);
      if (init.alwaysNegotiateDataChannels != _configuration.alwaysNegotiateDataChannels ||
          init.rtpHeaderEncryptionPolicy != _configuration.rtpHeaderEncryptionPolicy ||
          init.tcpListen != _configuration.tcpListen) {
        throw RTCException(webrtc::RTCErrorType::INVALID_MODIFICATION,
                           "alwaysNegotiateDataChannels, rtpHeaderEncryptionPolicy and tcpListen can't be changed");
      }
    }
    auto error = pc->SetConfiguration(init.AppliedOnTopOf(pc->GetConfiguration()));
    if (!error.ok()) {
      throw RTCException(error);
    }

    const TrackedLock lock(_connectionMutex);
    auto certificates = _configuration.certificates;
    _configuration = init;
    if (!_configuration.certificates) {
      _configuration.certificates = certificates;
    }
  }

  void RTCPeerConnection::RestartIce() {
    auto pc = connection();
    if (!pc) {
      return;
    }

    BlockingCallOn(_factory->signalingThread(), [&pc]() {
      const bool hasCredentialsToReplace = pc->local_description() != nullptr;
      if (hasCredentialsToReplace) {
        pc->RestartIce();
      }
    });
  }

  bool RTCPeerConnection::ShouldFireNegotiationNeededEvent(uint32_t eventId) {
    auto pc = connection();
    return pc && pc->ShouldFireNegotiationNeededEvent(eventId);
  }

  Binding::UnboundMailboxId RTCPeerConnection::Close() {
    const auto gathering = GetIceGatheringState();
    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> pc;
    {
      const TrackedLock lock(_connectionMutex);
      pc = std::move(_openConnection);
      if (pc) {
        _closedConnection = pc;
        _closedIceGatheringState = gathering;
      }
    }

    _descriptionViews.ChangeTransceivers([](DescriptionViews::TransceiverView &view) {
      view.state = {.mid = view.state.mid,
                    .currentDirection = webrtc::RtpTransceiverDirection::kStopped,
                    .stopping = true,
                    .stopped = true};
    });
    Parking::StopHereIfHeld("connection.close");
    // race: channels and transports are unbound before libwebrtc closes them, so only remote tracks still fire events
    const auto unbound = Unbind();
    _wrappers.ForEachChannel([](RTCDataChannel &channel) { channel.OnPeerConnectionClosed(); });
    UnbindTransports(pc);

    if (pc) {
      pc->Close();
      for (const auto &transceiver : pc->GetTransceivers()) {
        Wrap<RTCRtpTransceiver>(transceiver)->GetReceiver()->GetTrack()->OnPeerConnectionClosed();
        if (auto sender = RTCRtpSender::registry().Find(transceiver->sender().get())) {
          sender->ReleaseTransform();
        }
        if (auto receiver = RTCRtpReceiver::registry().Find(transceiver->receiver().get())) {
          receiver->ReleaseTransform();
        }
      }
    }

    _wrappers.Release();
    return unbound;
  }

  void RTCPeerConnection::OnRenegotiationNeeded() {
    // libwebrtc: the legacy event, which OnNegotiationNeededEvent replaces
  }

  void RTCPeerConnection::OnNegotiationNeededEvent(uint32_t eventId) {
    AssertRunsOn(_factory->signalingThread());
    Emit("negotiationneeded", eventId);
  }

} // namespace python_webrtc
