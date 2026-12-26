//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <algorithm>
#include <map>
#include <tuple>
#include <utility>

#include <api/rtp_parameters.h>
#include <media/base/media_constants.h>
#include <pc/rtp_sender.h>
#include <pc/rtp_sender_proxy.h>
#include <pc/session_description.h>

#include "../../media/sframe_transform.h"
#include "../../utils/parking.h"
#include "../peer_connection_factory.h"
#include "../rtc_rtp_receiver.h"
#include "create_session_description_observer.h"
#include "sdp.h"
#include "set_session_description_observer.h"

namespace python_webrtc {

  // the snapshots Python didn't apply (like while it has no loop) aren't going to be
  static constexpr size_t kMaxPendingSnapshots = 32;

  namespace {
    bool isNegotiated(webrtc::PeerConnectionInterface &pc, const std::string &mid) {
      const auto has = [&mid](const webrtc::SessionDescriptionInterface *description) {
        return description != nullptr && description->description()->GetContentByName(mid) != nullptr;
      };
      return has(pc.current_local_description()) || has(pc.current_remote_description());
    }

    // Rolls a local offer back. That deletes the channels of the media sections it takes back, but their senders would
    // keep the SSRC they sent with. The next remote offer gives them a new channel, which has no such stream until the
    // answer: a track set in between would abort the process. Reset before, as the rollback restores the encodings.
    void rollBack(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                  webrtc::scoped_refptr<webrtc::SetLocalDescriptionObserverInterface> observer) {
      for (const auto &transceiver : pc->GetTransceivers()) {
        const auto mid = transceiver->mid();
        if (mid && !isNegotiated(*pc, *mid)) {
          using Sender = webrtc::RtpSenderProxyWithInternal<webrtc::RtpSenderInternal>;
          const auto sender = transceiver->sender();
          static_cast<Sender *>(sender.get())->internal()->SetSsrc(0);
        }
      }
      pc->SetLocalDescription(webrtc::CreateSessionDescription(webrtc::SdpType::kRollback, ""), std::move(observer));
    }

  } // namespace

  class RTCPeerConnection::HeldOperationEvents {
  public:
    HeldOperationEvents(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                        std::vector<std::shared_ptr<RTCIceTransport>> iceTransports,
                        const std::shared_ptr<RTCPeerConnection> &connection, bool holdGathering)
        : _connection(connection), _gatheringHeld(holdGathering) {
      connection->_heldTransportStates.Hold();
      if (holdGathering) {
        connection->_heldGathering.Hold();
      }
      for (auto &iceTransport : iceTransports) {
        if (!iceTransport->IsHeld()) {
          iceTransport->Hold();
          _iceTransports.push_back(std::move(iceTransport));
        }
      }
      for (const auto &transceiver : pc->GetTransceivers()) {
        auto track = MediaStreamTrack::registry().Find(transceiver->receiver()->track().get());
        if (track) {
          track->HoldEnded();
          _tracks.emplace_back(std::move(track));
        }
      }
    }

    // also when the operation fails before it starts
    ~HeldOperationEvents() { Release(); }

    HeldOperationEvents(const HeldOperationEvents &) = delete;
    HeldOperationEvents &operator=(const HeldOperationEvents &) = delete;

    void Release() {
      const std::scoped_lock lock(_mutex);
      for (const auto &track : _tracks) {
        track->ReleaseEnded();
      }
      _tracks.clear();
      for (const auto &iceTransport : _iceTransports) {
        iceTransport->Release();
      }
      _iceTransports.clear();
      if (auto connection = _connection.lock()) {
        connection->_heldTransportStates.Release();
        if (_gatheringHeld) {
          connection->_heldGathering.Release();
        }
      }
      _connection.reset();
    }

  private:
    std::mutex _mutex;
    std::vector<std::shared_ptr<MediaStreamTrack>> _tracks;
    std::vector<std::shared_ptr<RTCIceTransport>> _iceTransports;
    // whose transport states and local gathering are held
    std::weak_ptr<RTCPeerConnection> _connection;
    bool _gatheringHeld;
  };

  namespace {

    bool canSetLocal(webrtc::SdpType type, RTCPeerConnection::SignalingState state) {
      using SignalingState = RTCPeerConnection::SignalingState;
      if (type == webrtc::SdpType::kOffer) {
        return state == SignalingState::kStable || state == SignalingState::kHaveLocalOffer;
      }
      if (type == webrtc::SdpType::kRollback) {
        // webrtc-pc rejects a rollback of a provisional answer
        return state == SignalingState::kHaveLocalOffer;
      }
      return state == SignalingState::kHaveRemoteOffer || state == SignalingState::kHaveLocalPrAnswer;
    }

    bool isSFrame(const std::shared_ptr<RtpTransform> &transform) {
      return dynamic_cast<const SFrameTransform *>(transform.get()) != nullptr;
    }

    bool sframeVideo(const webrtc::RtpTransceiverInterface &transceiver) {
      if (transceiver.media_type() != webrtc::MediaType::VIDEO || transceiver.stopping()) {
        return false;
      }
      auto sender = RTCRtpSender::registry().Find(transceiver.sender().get());
      auto receiver = RTCRtpReceiver::registry().Find(transceiver.receiver().get());
      return (sender && isSFrame(sender->GetTransform())) || (receiver && isSFrame(receiver->GetTransform()));
    }

    bool isImplicit(const std::optional<RTCSessionDescriptionInit> &init) {
      return !init || (init->sdp.empty() && init->type != webrtc::SdpType::kRollback);
    }

    bool hasSFrameVideo(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
      return std::ranges::any_of(pc->GetTransceivers(),
                                 [](const auto &transceiver) { return sframeVideo(*transceiver); });
    }

    using Transceiver = webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>;

    // in an offer, transceivers without a mid take the free sections in order, as libwebrtc assigns them
    std::map<std::string, Transceiver> transceiversByMid(const std::vector<Transceiver> &transceivers,
                                                         const webrtc::SessionDescription &description, bool offer) {
      std::map<std::string, Transceiver> byMid;
      std::vector<Transceiver> unassigned;
      for (const auto &transceiver : transceivers) {
        if (auto mid = transceiver->mid()) {
          byMid.emplace(*mid, transceiver);
        } else if (!transceiver->stopping()) {
          unassigned.push_back(transceiver);
        }
      }
      if (!offer) {
        return byMid;
      }
      auto next = unassigned.begin();
      for (const auto &content : description.contents()) {
        const auto *media = content.media_description();
        if (next == unassigned.end()) {
          break;
        }
        if (content.rejected || byMid.contains(content.mid()) || media == nullptr ||
            (media->type() != webrtc::MediaType::AUDIO && media->type() != webrtc::MediaType::VIDEO)) {
          continue;
        }
        if (media->type() != (*next)->media_type()) {
          break;
        }
        byMid.emplace(content.mid(), *next++);
      }
      return byMid;
    }

    bool hasDependencyDescriptor(const webrtc::MediaContentDescription &media) {
      return std::ranges::any_of(media.rtp_header_extensions(), [](const webrtc::RtpExtension &extension) {
        // NOLINTNEXTLINE(cppcoreguidelines-pro-bounds-array-to-pointer-decay): libwebrtc's URIs are char arrays
        return extension.uri == webrtc::RtpExtension::kDependencyDescriptorUri;
      });
    }

    bool isRaw(const webrtc::Codec &codec) {
      return codec.packetization == webrtc::kPacketizationParamRaw;
    }

    bool offeredRaw(const webrtc::SessionDescriptionInterface *offer, const std::string &mid,
                    const webrtc::Codec &codec) {
      const auto *content = offer != nullptr ? offer->description()->GetContentByName(mid) : nullptr;
      if (content == nullptr || content->media_description() == nullptr) {
        return false;
      }
      return std::ranges::any_of(content->media_description()->codecs(), [&](const webrtc::Codec &offered) {
        return offered.id == codec.id && isRaw(offered);
      });
    }

    void setCreated(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc, webrtc::SdpType type,
                    const std::string &sdp, const webrtc::scoped_refptr<SetLocalDescriptionObserver> &observer,
                    Completion &completion) {
      std::optional<RTCCallbackException> error;
      auto description = parseDescription(RTCSessionDescriptionInit(type, sdp), error);
      if (error) {
        completion.Fail(*error);
        return;
      }
      pc->SetLocalDescription(std::move(description), observer);
    }

    std::vector<const webrtc::SessionDescriptionInterface *>
    liveDescriptions(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
      return {pc->current_local_description(), pc->current_remote_description(), pc->pending_local_description(),
              pc->pending_remote_description()};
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

    auto observer = webrtc::make_ref_counted<CreateSessionDescriptionObserver>(
        weak_from_this(), std::make_shared<Completion>(std::move(completion)));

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

    auto observer = webrtc::make_ref_counted<CreateSessionDescriptionObserver>(
        weak_from_this(), std::make_shared<Completion>(std::move(completion)));
    pc->CreateAnswer(observer.get(), webrtc::PeerConnectionInterface::RTCOfferAnswerOptions());
  }

  void RTCPeerConnection::PrepareCreatedDescription(webrtc::SessionDescriptionInterface &description) {
    auto pc = connection();
    if (!pc) {
      return;
    }
    const bool offer = description.GetType() == webrtc::SdpType::kOffer;
    const auto *remoteOffer = offer ? nullptr : pc->remote_description();
    for (const auto &[mid, transceiver] : transceiversByMid(pc->GetTransceivers(), *description.description(), offer)) {
      auto *content = description.description()->GetContentByName(mid);
      if (content == nullptr || content->rejected || !sframeVideo(*transceiver)) {
        continue;
      }
      auto *media = content->media_description();
      // only the dependency descriptor tells key frames of raw packetization
      if (!hasDependencyDescriptor(*media)) {
        continue;
      }
      auto codecs = media->codecs();
      for (auto &codec : codecs) {
        if (codec.IsMediaCodec() && (offer || offeredRaw(remoteOffer, mid, codec))) {
          codec.packetization = std::string(webrtc::kPacketizationParamRaw);
        }
      }
      media->set_codecs(codecs);
    }
  }

  void RTCPeerConnection::SaveCreatedDescription(const RTCSessionDescriptionInit &description) {
    const std::scoped_lock lock(_createdMutex);
    (description.type == webrtc::SdpType::kOffer ? _lastOffer : _lastAnswer) = description.sdp;
  }

  std::function<void(webrtc::RTCError)>
  RTCPeerConnection::DescriptionCompletion(std::shared_ptr<Completion> completion,
                                           const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                           DescriptionKind kind) {
    const bool remote = kind == DescriptionKind::kRemote;
    // a local description starts gathering, the candidates come after it
    auto held = std::make_shared<HeldOperationEvents>(pc, IceTransports(), shared_from_this(), !remote);
    if (remote) {
      SnapshotRemoteStreams(pc);
    }
    return [weak = weak_from_this(), completion = std::move(completion), held, remote](webrtc::RTCError error) {
      auto self = weak.lock();
      if (!self || self->IsClosed()) {
        completion->Fail(RTCCallbackException(closedError(remote ? "setRemoteDescription" : "setLocalDescription")));
      } else if (error.ok()) {
        const auto current = self->connection();
        self->_remoteDescribed = current && current->remote_description() != nullptr;
        if (remote) {
          // a new remote description may reuse the address of the one the end of candidates was for
          const std::scoped_lock lock(self->_remoteEndOfCandidatesMutex);
          self->_remoteEndOfCandidates.clear();
          self->_remoteEndOfCandidatesDescription = nullptr;
        }
        // the descriptions as the operation left them, before candidates gathered later
        const auto snapshot = self->SnapshotDescriptions();
        self->_completionSnapshot = snapshot;
        const auto sctp = self->SctpTransportsOf(self->connection());
        auto created = self->WrapTransports(sctp);
        self->UpdateMaxMessageSize(sctp);
        self->MarkIceRolesKnown();
        self->EmitDeferredSignaling(snapshot);
        if (remote) {
          self->RecordRemoteDescriptionCandidates();
          // before the operation resolves, as the track events of a description are
          self->FireRemoteStreamChanges();
        }
        completion->Succeed();
        // their gathering events come after the operation
        for (const auto &iceTransport : created) {
          iceTransport->CreatedByDescription();
        }
      } else {
        self->EmitDeferredSignaling(std::nullopt);
        completion->Fail(RTCCallbackException(std::move(error)));
      }
      Parking::At("description.completed");
      held->Release();
    };
  }

  void RTCPeerConnection::SetLocalDescription(std::shared_ptr<Mailbox> mailbox, uint64_t token,
                                              const std::optional<RTCSessionDescriptionInit> &init) {
    Completion completion(std::move(mailbox), token);
    // parsed off the signaling thread, its errors reported after the state's
    ParsedDescription description;
    std::optional<RTCCallbackException> error;
    bool modified = false;
    if (init && !isImplicit(init)) {
      if (init->type != webrtc::SdpType::kRollback) {
        const std::scoped_lock lock(_createdMutex);
        modified = fingerprintChanged(init->type == webrtc::SdpType::kOffer ? _lastOffer : _lastAnswer, init->sdp);
      }
      description = parseDescription(*init, error);
    }

    _factory->signalingThread()->PostTask([weak = weak_from_this(), completion = std::move(completion), init,
                                           description = std::move(description), error = std::move(error),
                                           modified]() mutable {
      if (auto self = weak.lock()) {
        self->ApplyLocalDescription(std::move(completion), init, std::move(description), error, modified);
      }
    });
  }

  void RTCPeerConnection::ApplyLocalDescription(Completion completion,
                                                const std::optional<RTCSessionDescriptionInit> &init,
                                                ParsedDescription description,
                                                const std::optional<RTCCallbackException> &error, bool modified) {
    _deferSignaling = false;
    auto pc = connection();
    auto state = pc ? pc->signaling_state() : SignalingState::kClosed;
    if (state == SignalingState::kClosed) {
      completion.Fail(RTCCallbackException(closedError("setLocalDescription")));
      return;
    }
    if (init && !canSetLocal(init->type, state)) {
      completion.Fail(RTCCallbackException(
          webrtc::RTCErrorType::INVALID_STATE,
          "Failed to execute 'setLocalDescription' on 'RTCPeerConnection': The description type doesn't match "
          "the signaling state."));
      return;
    }

    if (isImplicit(init)) {
      // without a type, an answer in the states that wait for one, an offer otherwise
      const bool waitsForAnswer =
          state == SignalingState::kHaveRemoteOffer || state == SignalingState::kHaveLocalPrAnswer;
      const auto implicitType = waitsForAnswer ? webrtc::SdpType::kAnswer : webrtc::SdpType::kOffer;
      auto type = init ? init->type : implicitType;
      auto shared = std::make_shared<Completion>(std::move(completion));
      auto complete = DescriptionCompletion(shared, pc, DescriptionKind::kLocal);
      const bool created = type == webrtc::SdpType::kOffer ||
                           (type == webrtc::SdpType::kAnswer && state == SignalingState::kHaveRemoteOffer);
      _deferSignaling = true;
      if (created && hasSFrameVideo(pc)) {
        // libwebrtc's own implicit description can't get raw packetization
        SetCreatedDescription(pc, type, std::move(complete), shared);
      } else if (created) {
        // libwebrtc creates the offer or the answer the signaling state calls for
        pc->SetLocalDescription(webrtc::make_ref_counted<SetLocalDescriptionObserver>(std::move(complete)));
      } else {
        SetImplicitAnswer(pc, type, std::move(complete), shared);
      }
      return;
    }

    if (modified) {
      completion.Fail(RTCCallbackException(
          webrtc::RTCErrorType::INVALID_MODIFICATION,
          "Failed to execute 'setLocalDescription' on 'RTCPeerConnection': The SDP does not match the previously "
          "generated SDP for this type"));
      return;
    }
    if (error) {
      completion.Fail(*error);
      return;
    }
    _deferSignaling = init && init->type != webrtc::SdpType::kRollback;
    auto complete =
        DescriptionCompletion(std::make_shared<Completion>(std::move(completion)), pc, DescriptionKind::kLocal);
    auto observer = webrtc::make_ref_counted<SetLocalDescriptionObserver>(std::move(complete));
    if (state == SignalingState::kHaveLocalOffer && init && init->type == webrtc::SdpType::kRollback) {
      rollBack(pc, std::move(observer));
      return;
    }
    pc->SetLocalDescription(std::move(description), std::move(observer));
  }

  void RTCPeerConnection::SetImplicitAnswer(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                            webrtc::SdpType type, std::function<void(webrtc::RTCError)> complete,
                                            const std::shared_ptr<Completion> &completion) {
    std::string lastAnswer;
    {
      const std::scoped_lock lock(_createdMutex);
      lastAnswer = _lastAnswer;
    }
    if (!lastAnswer.empty()) {
      setCreated(pc, type, lastAnswer, webrtc::make_ref_counted<SetLocalDescriptionObserver>(std::move(complete)),
                 *completion);
      return;
    }
    SetCreatedDescription(pc, type, std::move(complete), completion);
  }

  void RTCPeerConnection::SetCreatedDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                                webrtc::SdpType type, std::function<void(webrtc::RTCError)> complete,
                                                const std::shared_ptr<Completion> &completion) {
    auto observer = webrtc::make_ref_counted<SetLocalDescriptionObserver>(std::move(complete));
    auto apply = [pc, observer, type, completion](const RTCSessionDescription &created) {
      setCreated(pc, type, created.init().sdp, observer, *completion);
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
    std::optional<RTCCallbackException> error;
    auto description = parseDescription(init, error);
    if (description) {
      removeBlockedCandidates(*description);
    }
    _factory->signalingThread()->PostTask([weak = weak_from_this(), completion = std::move(completion),
                                           type = init.type, description = std::move(description),
                                           error = std::move(error)]() mutable {
      if (auto self = weak.lock()) {
        self->ApplyRemoteDescription(std::move(completion), type, std::move(description), error);
      }
    });
  }

  void RTCPeerConnection::ApplyRemoteDescription(Completion completion, webrtc::SdpType type,
                                                 ParsedDescription description,
                                                 const std::optional<RTCCallbackException> &error) {
    _deferSignaling = false;
    auto pc = connection();
    auto state = pc ? pc->signaling_state() : SignalingState::kClosed;
    if (state == SignalingState::kClosed) {
      completion.Fail(RTCCallbackException(closedError("setRemoteDescription")));
      return;
    }

    // the state's errors come before the SDP's
    const bool answer = type == webrtc::SdpType::kAnswer || type == webrtc::SdpType::kPrAnswer;
    const bool rollback = type == webrtc::SdpType::kRollback;
    if ((answer && state != SignalingState::kHaveLocalOffer && state != SignalingState::kHaveRemotePrAnswer) ||
        (rollback && state != SignalingState::kHaveRemoteOffer)) {
      completion.Fail(RTCCallbackException(
          webrtc::RTCErrorType::INVALID_STATE,
          "Failed to execute 'setRemoteDescription' on 'RTCPeerConnection': Called in wrong state: " +
              std::string(webrtc::PeerConnectionInterface::AsString(state))));
      return;
    }

    // shared by the rollback and the application of the description
    auto shared = std::make_shared<Completion>(std::move(completion));
    auto complete = std::make_shared<const std::function<void(webrtc::RTCError)>>(
        DescriptionCompletion(shared, pc, DescriptionKind::kRemote));
    auto parsed = std::make_shared<ParsedDescription>(std::move(description));
    auto apply = [this, parsed, error, complete, shared,
                  rollback](const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
      if (error) {
        shared->Fail(*error);
        return;
      }
      _deferSignaling = !rollback;
      pc->SetRemoteDescription(std::move(*parsed),
                               webrtc::make_ref_counted<SetRemoteDescriptionObserver>(
                                   [complete](webrtc::RTCError error) { (*complete)(std::move(error)); }));
    };

    if (type == webrtc::SdpType::kOffer && state == SignalingState::kHaveLocalOffer) {
      // an offer in have-local-offer rolls the local one back first (perfect negotiation),
      // even if the offer turns out to be invalid
      auto rollbackObserver = webrtc::make_ref_counted<SetLocalDescriptionObserver>(
          [weak = weak_from_this(), apply, complete](webrtc::RTCError rollbackError) {
            auto self = weak.lock();
            auto pc = self ? self->connection() : nullptr;
            if (!rollbackError.ok()) {
              (*complete)(std::move(rollbackError));
            } else if (!pc) {
              (*complete)(closedError("setRemoteDescription"));
            } else {
              self->RecordIceParametersAfterRollback();
              apply(pc);
            }
          });
      rollBack(pc, rollbackObserver);
      return;
    }

    apply(pc);
  }

  RTCPeerConnection::DescriptionView
  RTCPeerConnection::ReadDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                     DescriptionKind kind) {
    DescriptionView view;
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
      // the end of remote candidates, from addIceCandidate
      const std::scoped_lock lock(_remoteEndOfCandidatesMutex);
      if (_remoteEndOfCandidatesDescription == view.description && !_remoteEndOfCandidates.empty()) {
        init.sdp = addEndOfCandidates(init.sdp, &_remoteEndOfCandidates);
      }
    }
    return view;
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::GetDescription(DescriptionKind kind) {
    // close() keeps the descriptions
    auto pc = connection();
    if (!pc) {
      pc = closedConnection();
    }
    if (!pc) {
      return nullptr;
    }

    DescriptionView view;
    std::vector<const webrtc::SessionDescriptionInterface *> live;
    bool shown = false;
    bool read = false;
    uint64_t generation = 0;
    const bool bound = IsBound();
    const auto mailbox = MailboxId();
    {
      // the descriptions as the last event that changed them left them, until the next one
      const std::scoped_lock lock(_descriptionsMutex);
      generation = _descriptionsGeneration;
      auto &cached = _liveDescriptions[static_cast<size_t>(kind)];
      if (bound && _shown && _shownGeneration == generation) {
        view = _shown->kinds[static_cast<size_t>(kind)];
        live = _shown->live;
        shown = true;
      } else if (bound && cached && cached->generation == generation && cached->mailbox == mailbox) {
        view = cached->view;
        live = cached->live;
        read = true;
      }
    }
    if (!shown && !read) {
      // the description is owned by the peer connection and must be read on the signaling thread
      BlockingCallOn(_factory->signalingThread(), [&]() {
        view = ReadDescription(pc, kind);
        live = liveDescriptions(pc);
      });
      if (bound) {
        // kept until an event changes the descriptions again
        const std::scoped_lock lock(_descriptionsMutex);
        _liveDescriptions[static_cast<size_t>(kind)] =
            LiveDescription{.mailbox = mailbox, .generation = generation, .view = view, .live = live};
      }
    }

    const std::scoped_lock lock(_descriptionsMutex);
    // while events are delivered, a description only changes with them; without events it's always current
    auto &cached = _descriptionsCachedGeneration[static_cast<size_t>(kind)];
    const bool refresh = shown || !IsBound() || cached != _descriptionsGeneration;
    cached = _descriptionsGeneration;
    return FindOrCreateDescription(view, live, refresh);
  }

  std::shared_ptr<RTCSessionDescription> RTCPeerConnection::FindOrCreateDescription(
      const DescriptionView &view, const std::vector<const webrtc::SessionDescriptionInterface *> &live, bool refresh) {
    // descriptions that aren't set anymore are forgotten, so a new one at the same address is a new object
    std::vector<std::pair<const webrtc::SessionDescriptionInterface *, std::shared_ptr<RTCSessionDescription>>> kept;
    std::shared_ptr<RTCSessionDescription> result;
    for (auto &entry : _descriptions) {
      if (std::ranges::find(live, entry.first) == live.end()) {
        continue;
      }
      const auto &init = entry.second->init();
      if (view.init && entry.first == view.description && init.type == view.init->type &&
          (!refresh || init.sdp == view.init->sdp)) {
        result = entry.second;
      }
      kept.push_back(std::move(entry));
    }
    // set with the description
    if (view.init && !result) {
      result = std::make_shared<RTCSessionDescription>(*view.init);
      kept.emplace_back(view.description, result);
    }
    std::swap(_descriptions, kept);
    return result;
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
      const std::scoped_lock lock(_descriptionsMutex);
      _shown.reset();
      return 0;
    }
    DescriptionsSnapshot snapshot;
    auto view = [&snapshot](DescriptionKind kind) -> DescriptionView & {
      return snapshot.kinds[static_cast<size_t>(kind)];
    };
    for (auto kind : {DescriptionKind::kCurrentLocal, DescriptionKind::kCurrentRemote, DescriptionKind::kPendingLocal,
                      DescriptionKind::kPendingRemote}) {
      view(kind) = ReadDescription(pc, kind);
      snapshot.live.push_back(view(kind).description);
    }
    // the pending description if there's one, else the current one (webrtc-pc)
    for (auto [kind, pending, current] :
         {std::tuple(DescriptionKind::kLocal, DescriptionKind::kPendingLocal, DescriptionKind::kCurrentLocal),
          std::tuple(DescriptionKind::kRemote, DescriptionKind::kPendingRemote, DescriptionKind::kCurrentRemote)}) {
      view(kind) = view(pending).description != nullptr ? view(pending) : view(current);
    }
    for (const auto &transceiver : pc->GetTransceivers()) {
      snapshot.transceivers.push_back({.sender = RTCRtpSender::registry().GetOrCreate(_factory, transceiver->sender()),
                                       .state = TransceiverState::Of(*transceiver)});
    }
    const std::scoped_lock lock(_descriptionsMutex);
    auto id = ++_lastSnapshot;
    _snapshots.emplace(id, std::move(snapshot));
    while (_snapshots.size() > kMaxPendingSnapshots) {
      _snapshots.erase(_snapshots.begin());
    }
    return id;
  }

  void RTCPeerConnection::ApplyDescriptions(std::optional<uint64_t> snapshot) {
    const std::scoped_lock lock(_descriptionsMutex);
    auto it = _snapshots.find(snapshot.value_or(_completionSnapshot));
    if (it == _snapshots.end()) {
      return;
    }
    // shown until the next event that changes them
    _shown = std::move(it->second);
    _shownGeneration = _descriptionsGeneration;
    _snapshots.erase(_snapshots.begin(), std::next(it));
  }

  void RTCPeerConnection::RefreshDescriptions() {
    const std::scoped_lock lock(_descriptionsMutex);
    ++_descriptionsGeneration;
  }

} // namespace python_webrtc
