//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <utility>
#include <variant>
#include <vector>

#include <pc/rtp_sender.h>
#include <pc/rtp_sender_proxy.h>
#include <pc/session_description.h>

#include "../../utils/libwebrtc_thread.h"
#include "../../utils/parking.h"
#include "../peer_connection_factory.h"
#include "create_session_description_observer.h"
#include "held_operation_events.h"
#include "sdp.h"
#include "set_session_description_observer.h"
#include "sframe_packetization.h"

namespace python_webrtc {

  namespace {
    bool isNegotiated(webrtc::PeerConnectionInterface &pc, const std::string &mid) {
      const auto has = [&mid](const webrtc::SessionDescriptionInterface *description) {
        return description != nullptr && description->description()->GetContentByName(mid) != nullptr;
      };
      return has(pc.current_local_description()) || has(pc.current_remote_description());
    }

    // libwebrtc: a rollback leaves senders the SSRC of a deleted channel, and a track set before the next answer fails
    void forgetSsrcsOfUnnegotiatedSenders(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
      for (const auto &transceiver : pc->GetTransceivers()) {
        const auto mid = transceiver->mid();
        if (mid && !isNegotiated(*pc, *mid)) {
          using Sender = webrtc::RtpSenderProxyWithInternal<webrtc::RtpSenderInternal>;
          const auto sender = transceiver->sender();
          static_cast<Sender *>(sender.get())->internal()->SetSsrc(0);
        }
      }
    }

    void rollBackLocalOffer(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                            webrtc::scoped_refptr<webrtc::SetLocalDescriptionObserverInterface> observer) {
      // libwebrtc: the rollback restores the encodings, so the SSRCs go first
      forgetSsrcsOfUnnegotiatedSenders(pc);
      pc->SetLocalDescription(webrtc::CreateSessionDescription(webrtc::SdpType::kRollback, ""), std::move(observer));
    }

    using SignalingState = RTCPeerConnection::SignalingState;
    using Description = std::unique_ptr<webrtc::SessionDescriptionInterface>;

    bool canSetLocal(webrtc::SdpType type, SignalingState state) {
      if (type == webrtc::SdpType::kOffer) {
        return state == SignalingState::kStable || state == SignalingState::kHaveLocalOffer;
      }
      if (type == webrtc::SdpType::kRollback) {
        // spec: a provisional answer can't be rolled back
        return state == SignalingState::kHaveLocalOffer;
      }
      return state == SignalingState::kHaveRemoteOffer || state == SignalingState::kHaveLocalPrAnswer;
    }

    bool canSetRemote(webrtc::SdpType type, SignalingState state) {
      if (type == webrtc::SdpType::kAnswer || type == webrtc::SdpType::kPrAnswer) {
        return state == SignalingState::kHaveLocalOffer || state == SignalingState::kHaveRemotePrAnswer;
      }
      if (type == webrtc::SdpType::kRollback) {
        return state == SignalingState::kHaveRemoteOffer;
      }
      // spec: an offer rolls a local one back first, even if it turns out to be invalid
      return true;
    }

    bool isImplicit(const std::optional<RTCSessionDescriptionInit> &init) {
      return !init || (init->sdp.empty() && init->type != webrtc::SdpType::kRollback);
    }

    void parseAndSetLocal(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc, webrtc::SdpType type,
                          const std::string &sdp, const webrtc::scoped_refptr<SetLocalDescriptionObserver> &observer,
                          const Completion &completion) {
      auto parsed = parseDescription(RTCSessionDescriptionInit(type, sdp));
      if (const auto *error = std::get_if<RTCCallbackException>(&parsed)) {
        completion.Fail(*error);
        return;
      }
      pc->SetLocalDescription(std::get<Description>(std::move(parsed)), observer);
    }

  } // namespace

  void RTCPeerConnection::CreateOffer(std::shared_ptr<Mailbox> mailbox, uint64_t token, bool iceRestart) {
    Completion completion(std::move(mailbox), token);
    auto pc = connection();
    auto state = pc ? pc->signaling_state() : SignalingState::kClosed;
    if (state == SignalingState::kClosed) {
      completion.Fail(RTCCallbackException(closedError("createOffer")));
      return;
    }
    if (state != SignalingState::kStable && state != SignalingState::kHaveLocalOffer) {
      completion.Fail(
          RTCCallbackException(webrtc::RTCErrorType::INVALID_STATE,
                               "Failed to execute 'createOffer' on 'RTCPeerConnection': Called in wrong state: " +
                                   std::string(webrtc::PeerConnectionInterface::AsString(state))));
      return;
    }

    auto observer = webrtc::make_ref_counted<CreateSessionDescriptionObserver>(weak_from_this(), std::move(completion));

    auto options = webrtc::PeerConnectionInterface::RTCOfferAnswerOptions();
    options.ice_restart = iceRestart;

    pc->CreateOffer(observer.get(), options);
  }

  void RTCPeerConnection::CreateAnswer(std::shared_ptr<Mailbox> mailbox, uint64_t token) {
    Completion completion(std::move(mailbox), token);
    auto pc = connection();
    if (!pc || pc->signaling_state() == SignalingState::kClosed) {
      completion.Fail(RTCCallbackException(closedError("createAnswer")));
      return;
    }

    auto observer = webrtc::make_ref_counted<CreateSessionDescriptionObserver>(weak_from_this(), std::move(completion));
    pc->CreateAnswer(observer.get(), webrtc::PeerConnectionInterface::RTCOfferAnswerOptions());
  }

  void RTCPeerConnection::SaveCreatedDescription(const RTCSessionDescriptionInit &description) {
    const std::scoped_lock lock(_createdMutex);
    (description.type == webrtc::SdpType::kOffer ? _lastCreatedOffer : _lastCreatedAnswer) = description.sdp;
  }

  std::shared_ptr<RTCPeerConnection::HeldOperationEvents>
  RTCPeerConnection::HoldEvents(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                DescriptionKind kind) {
    const bool startsGathering = kind == DescriptionKind::kLocal;
    return std::make_shared<HeldOperationEvents>(pc, WrappedIceTransports(), shared_from_this(), startsGathering);
  }

  RTCPeerConnection::DescriptionCallback
  RTCPeerConnection::FinishThenRelease(DescriptionKind kind, Completion completion,
                                       std::shared_ptr<HeldOperationEvents> held) {
    return [weak = weak_from_this(), kind, completion = std::move(completion),
            held = std::move(held)](webrtc::RTCError error) {
      auto self = weak.lock();
      if (self && !self->IsClosed()) {
        AssertRunsOn(self->_factory->signalingThread());
        self->FinishDescription(kind, completion, std::move(error));
      } else {
        const bool remote = kind == DescriptionKind::kRemote;
        completion.Fail(RTCCallbackException(closedError(remote ? "setRemoteDescription" : "setLocalDescription")));
      }
      Parking::StopHereIfHeld("description.completed");
      held->Release();
    };
  }

  void RTCPeerConnection::FinishDescription(DescriptionKind kind, const Completion &completion,
                                            webrtc::RTCError error) {
    if (error.ok()) {
      OnDescriptionApplied(kind, completion);
      return;
    }
    EmitDeferredSignaling(std::nullopt);
    completion.Fail(RTCCallbackException(std::move(error)));
  }

  void RTCPeerConnection::OnDescriptionApplied(DescriptionKind kind, const Completion &completion) {
    const bool remote = kind == DescriptionKind::kRemote;
    const auto current = connection();
    _remoteDescribed = current && current->remote_description() != nullptr;
    if (remote) {
      _remoteEndOfCandidates.Forget();
    }
    const auto snapshotBeforeCompletion = SnapshotDescriptions();
    _descriptionViews.SetCompletedOperation(snapshotBeforeCompletion);
    const auto sctp = SctpTransportsOf(connection());
    auto created = WrapTransports(sctp);
    UpdateMaxMessageSize(sctp);
    MarkIceRolesKnown();
    EmitDeferredSignaling(snapshotBeforeCompletion);
    if (remote) {
      RecordRemoteDescriptionCandidates();
      // spec: the track events of a description fire before its operation resolves
      FireRemoteStreamChanges();
    }
    completion.Succeed();
    // spec: new transports start gathering once the operation has resolved
    for (const auto &iceTransport : created) {
      iceTransport->ShowNewThenEmitGathering();
    }
  }

  void RTCPeerConnection::SetLocalDescription(std::shared_ptr<Mailbox> mailbox, uint64_t token,
                                              const std::optional<RTCSessionDescriptionInit> &init) {
    Completion completion(std::move(mailbox), token);
    // spec: the error of a wrong state comes before the ones of the SDP, so the request carries those
    LocalDescriptionRequest request{.init = init};
    if (init && !isImplicit(init)) {
      if (init->type != webrtc::SdpType::kRollback) {
        const std::scoped_lock lock(_createdMutex);
        request.fingerprintChanged = fingerprintChanged(
            init->type == webrtc::SdpType::kOffer ? _lastCreatedOffer : _lastCreatedAnswer, init->sdp);
      }
      request.parsed = parseDescription(*init);
    }

    _factory->signalingThread()->PostTask(
        [weak = weak_from_this(), completion = std::move(completion), request = std::move(request)]() mutable {
          if (auto self = weak.lock()) {
            AssertRunsOn(self->_factory->signalingThread());
            self->ApplyLocalDescription(std::move(completion), std::move(request));
          }
        });
  }

  void RTCPeerConnection::ApplyLocalDescription(Completion completion, LocalDescriptionRequest request) {
    _deferSignaling = false;
    auto pc = connection();
    auto state = pc ? pc->signaling_state() : SignalingState::kClosed;
    if (state == SignalingState::kClosed) {
      completion.Fail(RTCCallbackException(closedError("setLocalDescription")));
      return;
    }
    const auto &init = request.init;
    if (init && !canSetLocal(init->type, state)) {
      completion.Fail(RTCCallbackException(
          webrtc::RTCErrorType::INVALID_STATE,
          "Failed to execute 'setLocalDescription' on 'RTCPeerConnection': The description type doesn't match "
          "the signaling state."));
      return;
    }

    if (isImplicit(init)) {
      SetImplicitDescription(pc, init, state, completion);
      return;
    }

    if (request.fingerprintChanged) {
      completion.Fail(RTCCallbackException(
          webrtc::RTCErrorType::INVALID_MODIFICATION,
          "Failed to execute 'setLocalDescription' on 'RTCPeerConnection': The SDP does not match the previously "
          "generated SDP for this type"));
      return;
    }
    if (const auto *error = std::get_if<RTCCallbackException>(&request.parsed)) {
      completion.Fail(*error);
      return;
    }
    _deferSignaling = init && init->type != webrtc::SdpType::kRollback;
    auto observer = webrtc::make_ref_counted<SetLocalDescriptionObserver>(
        FinishThenRelease(DescriptionKind::kLocal, std::move(completion), HoldEvents(pc, DescriptionKind::kLocal)));
    if (state == SignalingState::kHaveLocalOffer && init && init->type == webrtc::SdpType::kRollback) {
      rollBackLocalOffer(pc, std::move(observer));
      return;
    }
    pc->SetLocalDescription(std::get<Description>(std::move(request.parsed)), std::move(observer));
  }

  void RTCPeerConnection::SetImplicitDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                                 const std::optional<RTCSessionDescriptionInit> &init,
                                                 SignalingState state, const Completion &completion) {
    const bool waitsForAnswer =
        state == SignalingState::kHaveRemoteOffer || state == SignalingState::kHaveLocalPrAnswer;
    const auto implicitType = waitsForAnswer ? webrtc::SdpType::kAnswer : webrtc::SdpType::kOffer;
    auto type = init ? init->type : implicitType;
    auto complete = FinishThenRelease(DescriptionKind::kLocal, completion, HoldEvents(pc, DescriptionKind::kLocal));
    const bool libwebrtcCanCreateIt = type == webrtc::SdpType::kOffer ||
                                      (type == webrtc::SdpType::kAnswer && state == SignalingState::kHaveRemoteOffer);
    _deferSignaling = true;
    if (libwebrtcCanCreateIt && needsRawPacketization(pc)) {
      // libwebrtc: its own implicit description can't get raw packetization
      CreateAndSetDescription(pc, type, std::move(complete), completion);
    } else if (libwebrtcCanCreateIt) {
      pc->SetLocalDescription(webrtc::make_ref_counted<SetLocalDescriptionObserver>(std::move(complete)));
    } else {
      SetImplicitAnswer(pc, type, std::move(complete), completion);
    }
  }

  void RTCPeerConnection::SetImplicitAnswer(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                            webrtc::SdpType type, DescriptionCallback complete,
                                            const Completion &completion) {
    std::string lastAnswer;
    {
      const std::scoped_lock lock(_createdMutex);
      lastAnswer = _lastCreatedAnswer;
    }
    if (!lastAnswer.empty()) {
      parseAndSetLocal(pc, type, lastAnswer, webrtc::make_ref_counted<SetLocalDescriptionObserver>(std::move(complete)),
                       completion);
      return;
    }
    CreateAndSetDescription(pc, type, std::move(complete), completion);
  }

  void RTCPeerConnection::CreateAndSetDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                                  webrtc::SdpType type, DescriptionCallback complete,
                                                  const Completion &completion) {
    auto observer = webrtc::make_ref_counted<SetLocalDescriptionObserver>(std::move(complete));
    auto apply = [pc, observer, type, completion](const RTCSessionDescription &created) {
      parseAndSetLocal(pc, type, created.init().sdp, observer, completion);
    };
    auto createdObserver =
        webrtc::make_ref_counted<CreateSessionDescriptionObserver>(weak_from_this(), completion, std::move(apply));
    if (type == webrtc::SdpType::kOffer) {
      pc->CreateOffer(createdObserver.get(), webrtc::PeerConnectionInterface::RTCOfferAnswerOptions());
    } else {
      pc->CreateAnswer(createdObserver.get(), webrtc::PeerConnectionInterface::RTCOfferAnswerOptions());
    }
  }

  void RTCPeerConnection::SetRemoteDescription(std::shared_ptr<Mailbox> mailbox, uint64_t token,
                                               const RTCSessionDescriptionInit &init) {
    Completion completion(std::move(mailbox), token);
    auto parsed = parseDescription(init);
    if (const auto *description = std::get_if<Description>(&parsed)) {
      removeBlockedCandidates(**description);
    }
    auto request = std::make_shared<RemoteDescriptionRequest>(
        RemoteDescriptionRequest{.type = init.type, .parsed = std::move(parsed), .completion = std::move(completion)});
    _factory->signalingThread()->PostTask([weak = weak_from_this(), request = std::move(request)]() mutable {
      if (auto self = weak.lock()) {
        AssertRunsOn(self->_factory->signalingThread());
        self->ApplyRemoteDescription(std::move(request));
      }
    });
  }

  void RTCPeerConnection::ApplyRemoteDescription(std::shared_ptr<RemoteDescriptionRequest> request) {
    _deferSignaling = false;
    auto pc = connection();
    auto state = pc ? pc->signaling_state() : SignalingState::kClosed;
    if (state == SignalingState::kClosed) {
      request->completion.Fail(RTCCallbackException(closedError("setRemoteDescription")));
      return;
    }

    if (!canSetRemote(request->type, state)) {
      request->completion.Fail(RTCCallbackException(
          webrtc::RTCErrorType::INVALID_STATE,
          "Failed to execute 'setRemoteDescription' on 'RTCPeerConnection': Called in wrong state: " +
              std::string(webrtc::PeerConnectionInterface::AsString(state))));
      return;
    }

    auto held = HoldEvents(pc, DescriptionKind::kRemote);
    _remoteStreamChanges.StartOperation(pc->GetTransceivers());
    auto complete = FinishThenRelease(DescriptionKind::kRemote, request->completion, std::move(held));

    const bool rollsBackLocalOffer =
        request->type == webrtc::SdpType::kOffer && state == SignalingState::kHaveLocalOffer;
    if (!rollsBackLocalOffer) {
      SetRemoteDescriptionOn(*pc, *request, std::move(complete));
      return;
    }
    rollBackLocalOffer(pc, webrtc::make_ref_counted<SetLocalDescriptionObserver>(
                               [weak = weak_from_this(), request = std::move(request),
                                complete = std::move(complete)](webrtc::RTCError rollbackError) {
                                 auto self = weak.lock();
                                 auto pc = self ? self->connection() : nullptr;
                                 if (!rollbackError.ok()) {
                                   complete(std::move(rollbackError));
                                 } else if (!pc) {
                                   complete(closedError("setRemoteDescription"));
                                 } else {
                                   AssertRunsOn(self->_factory->signalingThread());
                                   self->RecordIceParametersAfterRollback();
                                   self->SetRemoteDescriptionOn(*pc, *request, complete);
                                 }
                               }));
  }

  void RTCPeerConnection::SetRemoteDescriptionOn(webrtc::PeerConnectionInterface &pc, RemoteDescriptionRequest &request,
                                                 DescriptionCallback complete) {
    if (const auto *error = std::get_if<RTCCallbackException>(&request.parsed)) {
      request.completion.Fail(*error);
      return;
    }
    _deferSignaling = request.type != webrtc::SdpType::kRollback;
    pc.SetRemoteDescription(std::get<Description>(std::move(request.parsed)),
                            webrtc::make_ref_counted<SetRemoteDescriptionObserver>(std::move(complete)));
  }

} // namespace python_webrtc
