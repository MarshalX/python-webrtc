//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_ICE_TRANSPORT_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_ICE_TRANSPORT_H_

#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include <api/ice_transport_interface.h>
#include <p2p/base/ice_transport_internal.h>
#include <rtc_base/thread_annotations.h>

#include "../enums/enums.h"
#include "../models/python_webrtc/rtc_configuration.h"
#include "../models/python_webrtc/rtc_ice_candidate.h"
#include "../utils/binding.h"
#include "../utils/held_events.h"
#include "../utils/locked_function.h"
#include "../utils/native_object.h"
#include "../utils/surfaced.h"
#include "peer_connection_factory.h"
#include "registry.h"

namespace python_webrtc {

  struct StandaloneIce;

  class RTCIceTransport : public NativeObject<RTCIceTransport>, public Emitter<RTCIceTransport> {
  public:
    static constexpr const char *kName = "RTCIceTransport";

    explicit RTCIceTransport(std::shared_ptr<PeerConnectionFactory> factory,
                             webrtc::scoped_refptr<webrtc::IceTransportInterface> transport);

    ~RTCIceTransport();

    RTCIceTransport(const RTCIceTransport &) = delete;
    RTCIceTransport &operator=(const RTCIceTransport &) = delete;

    static void Init(pybind11::module &m);

    static Registry<RTCIceTransport, webrtc::IceTransportInterface> &registry();

    RTCIceComponent GetComponent();

    webrtc::IceGatheringState GetGatheringState();

    // libwebrtc: it sets the role with the offer, before an answer (or a provisional one) settles it
    webrtc::IceRole GetRole();

    webrtc::IceTransportState GetState();

    std::optional<IceCandidatePair> GetSelectedCandidatePair();

    std::vector<IceCandidateInit> GetLocalCandidates();

    std::vector<IceCandidateInit> GetRemoteCandidates();

    std::optional<IceCredentials> GetLocalParameters();

    std::optional<IceCredentials> GetRemoteParameters();

    void SurfaceState(webrtc::IceTransportState state);

    void SurfaceSelectedPair(std::optional<IceCandidatePair> pair);

    void SurfaceGatheringState(webrtc::IceGatheringState state);

    void OnRTCDtlsTransportStopped();

    void OnDropped();

    void OnPeerConnectionClosed();

    void SetRoleKnown();

    void EmitSelectedPairIfChanged();

    void ShowNewThenEmitGathering();

    void EmitGatheringComplete();

    void AddLocalCandidate(const IceCandidateInit &candidate);

    void AddRemoteCandidate(const IceCandidateInit &candidate);

    bool IsNamedAfter(const std::string &mid) const { return _mid == mid; }

    void SetLocalParameters(std::optional<IceCredentials> parameters);

    void SetRemoteParameters(std::optional<IceCredentials> parameters);

    using StateEmitter = bool(webrtc::IceTransportState previous, webrtc::IceTransportState state);

    void SetStateEmitter(std::function<StateEmitter> emitter);

    webrtc::IceTransportState GetLiveState();

    void StateChanged(bool bound, webrtc::IceTransportState previous);

    void EmitStateChange(webrtc::IceTransportState state);

    void Hold() { _held.Hold(); }

    void Release() { _held.Release(); }

    bool IsHeld() { return _held.IsHeld(); }

    // spec: webrtc-ice's transport without a connection
    static std::shared_ptr<RTCIceTransport> CreateStandalone(const std::shared_ptr<PeerConnectionFactory> &factory);

    bool IsStandalone() { return _standalone != nullptr; }

    void Gather(webrtc::PeerConnectionInterface::IceTransportsType policy,
                const std::vector<IceServerInit> &iceServers);

    void Start(const std::string &usernameFragment, const std::string &password, webrtc::IceRole role);

    void AddStandaloneRemoteCandidate(const std::string &candidate, const std::string &sdpMid, int sdpMLineIndex,
                                      const std::optional<std::string> &usernameFragment);

    UnboundMailboxId StopStandalone();

    void SurfaceLiveStates();

    void SurfaceLocalCandidate();

  private:
    struct StateChange {
      webrtc::IceTransportState previousState;
      webrtc::IceTransportState state;
      webrtc::IceGatheringState previousGatheringState;
      webrtc::IceGatheringState gatheringState;
    };

    template <typename... Args>
    void Emit(const char *name, const Args &...args) {
      _held.Emit([this, name, args...]() { Emitter::Emit(name, args...); });
    }

    enum class Pin : uint8_t { kNone, kState, kGatheringState };

    StateChange TakeSnapshot(Pin pin) RTC_RUN_ON(_factory->workerThread());

    void OnStateChanged(webrtc::IceTransportInternal * /*unused*/) RTC_RUN_ON(_factory->workerThread());

    void OnGatheringStateChanged(webrtc::IceTransportInternal * /*unused*/) RTC_RUN_ON(_factory->workerThread());

    void EmitState(webrtc::IceTransportState previous, webrtc::IceTransportState state);

    std::optional<IceCandidatePair> ReadSelectedCandidatePair();

    std::optional<IceCandidateInit> FindSignaledByPortAndProtocol(const webrtc::Candidate &candidate);

    std::vector<IceCandidateInit> SignaledCandidates();

    bool Stopped();

    std::shared_ptr<PeerConnectionFactory> _factory;
    HeldEvents _held;

    webrtc::IceTransportInternal *_subscribed RTC_GUARDED_BY(_factory->workerThread()) = nullptr;

    std::string _mid;

    std::mutex _mutex;
    RTCIceComponent _component RTC_GUARDED_BY(_mutex) = RTCIceComponent::kRtp;
    webrtc::IceTransportState _state RTC_GUARDED_BY(_mutex) = webrtc::IceTransportState::kNew;
    webrtc::IceGatheringState _gatheringState RTC_GUARDED_BY(_mutex) = webrtc::IceGatheringState::kIceGatheringNew;
    bool _connectionClosed RTC_GUARDED_BY(_mutex) = false;
    bool _dropped RTC_GUARDED_BY(_mutex) = false;
    webrtc::IceRole _role RTC_GUARDED_BY(_mutex) = webrtc::IceRole::ICEROLE_UNKNOWN;
    bool _roleKnown RTC_GUARDED_BY(_mutex) = false;
    Surfaced<webrtc::IceTransportState> _surfacedState;
    Surfaced<webrtc::IceGatheringState> _surfacedGatheringState;
    Surfaced<std::optional<IceCandidatePair>> _surfacedPair;
    std::optional<IceCandidatePair> _selectedPair RTC_GUARDED_BY(_mutex);
    std::vector<IceCandidateInit> _localCandidates RTC_GUARDED_BY(_mutex);
    std::vector<IceCandidateInit> _remoteCandidates RTC_GUARDED_BY(_mutex);
    std::optional<IceCredentials> _localParameters RTC_GUARDED_BY(_mutex);
    std::optional<IceCredentials> _remoteParameters RTC_GUARDED_BY(_mutex);
    LockedFunction<StateEmitter> _stateEmitter;

    std::shared_ptr<StandaloneIce> _standalone;
    // libwebrtc: it switches the role on a conflict, so this is the one start() asked for
    std::optional<webrtc::IceRole> _startedRole RTC_GUARDED_BY(_mutex);
    bool _stopped RTC_GUARDED_BY(_mutex) = false;
    size_t _surfacedLocalCandidates RTC_GUARDED_BY(_mutex) = 0;

    webrtc::scoped_refptr<webrtc::IceTransportInterface> _transport;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_ICE_TRANSPORT_H_
