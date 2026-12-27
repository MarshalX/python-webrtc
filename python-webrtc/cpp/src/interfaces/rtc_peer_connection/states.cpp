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
#include <utility>
#include <vector>

#include "../../utils/libwebrtc_thread.h"
#include "../../utils/parking.h"
#include "../peer_connection_factory.h"

namespace python_webrtc {

  namespace {

    using IceStates = std::vector<webrtc::IceTransportState>;

    template <typename... Wanted>
    bool anyIn(const IceStates &states, Wanted... wanted) {
      return std::ranges::any_of(states, [&](auto state) { return ((state == wanted) || ...); });
    }

    template <typename... Wanted>
    bool allIn(const IceStates &states, Wanted... wanted) {
      return std::ranges::all_of(states, [&](auto state) { return ((state == wanted) || ...); });
    }

    RTCPeerConnection::IceConnectionState iceConnectionStateOf(const IceStates &ice,
                                                               RTCPeerConnection::IceConnectionState previous) {
      using Ice = webrtc::IceTransportState;
      using State = RTCPeerConnection::IceConnectionState;
      if (anyIn(ice, Ice::kFailed)) {
        return State::kIceConnectionFailed;
      }
      if (anyIn(ice, Ice::kDisconnected)) {
        return State::kIceConnectionDisconnected;
      }
      if (allIn(ice, Ice::kNew, Ice::kClosed)) {
        return State::kIceConnectionNew;
      }
      if (anyIn(ice, Ice::kNew, Ice::kChecking)) {
        return State::kIceConnectionChecking;
      }
      if (allIn(ice, Ice::kCompleted, Ice::kClosed)) {
        return State::kIceConnectionCompleted;
      }
      if (allIn(ice, Ice::kConnected, Ice::kCompleted, Ice::kClosed)) {
        return State::kIceConnectionConnected;
      }
      return previous;
    }

  } // namespace

  template <typename T, typename State>
  bool RTCPeerConnection::EmitTransportStateOf(const std::weak_ptr<RTCPeerConnection> &connection,
                                               const std::weak_ptr<T> &transport, State previous, State state) {
    auto self = connection.lock();
    auto wrapper = transport.lock();
    const bool emitted = self && wrapper;
    if (emitted) {
      AssertRunsOn(self->_factory->workerThread());
      self->EmitTransportState(wrapper, previous, state);
    }
    return emitted;
  }

  template <typename T, typename State>
  // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): a change, from and to
  void RTCPeerConnection::EmitTransportState(const std::shared_ptr<T> &transport, State previous, State state) {
    if (IsClosed()) {
      return;
    }
    const bool bound = IsBound();
    const bool dispatch = bound && transport->IsBound();
    transport->StateChanged(bound || transport->IsBound(), previous);
    auto iceConnectionState = UpdateIceConnectionState(bound);
    DeliverOnSignalingThread([this, transport, state, dispatch, iceConnectionState]() {
      if (!dispatch) {
        transport->EmitStateChange(state);
      }
      EmitTransportStateChange(
          {.transport = transport, .state = state, .dispatch = dispatch, .iceConnectionState = iceConnectionState});
    });
  }

  void RTCPeerConnection::EmitTransportStateChange(TransportStateChange change) {
    _heldTransportStates.Emit([this, change = std::move(change)]() {
      Emit("_transportstatechange", change.transport, change.state, change.dispatch, change.iceConnectionState,
           change.connectionState);
    });
  }

  void RTCPeerConnection::EmitIceConnectionState() {
    if (IsClosed()) {
      return;
    }
    if (auto iceConnectionState = UpdateIceConnectionState(IsBound())) {
      DeliverOnSignalingThread(
          [this, iceConnectionState]() { EmitTransportStateChange({.iceConnectionState = iceConnectionState}); });
    }
  }

  void RTCPeerConnection::DeliverOnSignalingThread(std::function<void()> deliver) {
    _factory->signalingThread()->PostTask([weak = weak_from_this(), deliver = std::move(deliver)]() {
      if (auto self = weak.lock()) {
        deliver();
      }
    });
  }

  std::optional<RTCPeerConnection::IceConnectionState> RTCPeerConnection::UpdateIceConnectionState(bool bound) {
    IceStates states;
    std::vector<std::shared_ptr<RTCIceTransport>> iceTransports;
    for (const auto &dtls : _wrappers.GetDtlsTransports()) {
      auto ice = dtls->GetIceTransport();
      if (std::ranges::find(iceTransports, ice) == iceTransports.end()) {
        states.push_back(ice->GetLiveState());
        iceTransports.push_back(std::move(ice));
      }
    }

    const std::scoped_lock lock(_connectionStatesMutex);
    auto state = iceConnectionStateOf(states, _lastIceConnectionState);
    if (state == _lastIceConnectionState) {
      return std::nullopt;
    }
    _surfacedIceConnectionState.KeepShowing(bound, _lastIceConnectionState);
    _lastIceConnectionState = state;
    return state;
  }

  void RTCPeerConnection::Adopt(const std::shared_ptr<RTCDtlsTransport> &dtls) {
    auto ice = dtls->GetIceTransport();
    dtls->Inherit(*this);
    ice->Inherit(*this);
    ice->SetStateEmitter([weak = weak_from_this(), transport = std::weak_ptr(ice)](auto previous, auto state) {
      return EmitTransportStateOf(weak, transport, previous, state);
    });
    dtls->SetStateEmitter([weak = weak_from_this(), transport = std::weak_ptr(dtls)](auto previous, auto state) {
      return EmitTransportStateOf(weak, transport, previous, state);
    });
  }

  void RTCPeerConnection::SurfaceSignalingState(SignalingState state) {
    _surfacedSignalingState.Show(state);
  }

  void RTCPeerConnection::SurfaceIceConnectionState(IceConnectionState state) {
    _surfacedIceConnectionState.Show(state);
  }

  void RTCPeerConnection::SurfaceIceGatheringState(IceGatheringState state) {
    _surfacedIceGatheringState.Show(state);
  }

  void RTCPeerConnection::SurfaceConnectionState(PeerConnectionState state) {
    _surfacedConnectionState.Show(state);
  }

  RTCPeerConnection::PeerConnectionState RTCPeerConnection::GetConnectionState() {
    auto pc = connection();
    if (!pc) {
      return PeerConnectionState::kClosed;
    }
    PeerConnectionState state{};
    {
      const std::scoped_lock lock(_connectionStatesMutex);
      state = _lastConnectionState;
    }
    return _surfacedConnectionState.Read(IsBound(), [state]() { return state; });
  }

  RTCPeerConnection::SignalingState RTCPeerConnection::GetSignalingState() {
    auto pc = connection();
    if (!pc) {
      return SignalingState::kClosed;
    }
    return _surfacedSignalingState.Read(IsBound(), [this]() { return _signalingStateReadWithoutWaiting.load(); });
  }

  RTCPeerConnection::IceConnectionState RTCPeerConnection::GetIceConnectionState() {
    auto pc = connection();
    if (!pc) {
      return IceConnectionState::kIceConnectionClosed;
    }
    IceConnectionState state{};
    {
      const std::scoped_lock lock(_connectionStatesMutex);
      state = _lastIceConnectionState;
    }
    return _surfacedIceConnectionState.Read(IsBound(), [state]() { return state; });
  }

  RTCPeerConnection::IceGatheringState RTCPeerConnection::GetIceGatheringState() {
    auto pc = connection();
    if (!pc) {
      const TrackedLock lock(_connectionMutex);
      return _closedIceGatheringState;
    }
    return _surfacedIceGatheringState.Read(IsBound(), [&pc]() {
      Parking::StopHereIfHeld("connection.gatheringread");
      return pc->ice_gathering_state();
    });
  }

  void RTCPeerConnection::OnSignalingChange(SignalingState newState) {
    AssertRunsOn(_factory->signalingThread());
    _surfacedSignalingState.KeepShowing(IsBound(), _signalingStateReadWithoutWaiting.load());
    _signalingStateReadWithoutWaiting = newState;
    if (_deferSignaling) {
      // libwebrtc: a remote description changes the state before the transceivers, so the event waits for both
      _deferredSignaling = newState;
      return;
    }
    Emit("signalingstatechange", newState, SnapshotDescriptions());
  }

  void RTCPeerConnection::EmitDeferredSignaling(std::optional<uint64_t> snapshot) {
    _deferSignaling = false;
    auto tracks = std::exchange(_deferredTracks, {});
    if (auto state = std::exchange(_deferredSignaling, std::nullopt)) {
      Emit("signalingstatechange", *state, snapshot ? *snapshot : SnapshotDescriptions());
    }
    for (const auto &transceiver : tracks) {
      EmitTrack(transceiver);
    }
  }

  void RTCPeerConnection::OnIceConnectionChange(IceConnectionState /*unused*/) {
    // libwebrtc: the legacy state
  }

  void RTCPeerConnection::OnStandardizedIceConnectionChange(IceConnectionState /*unused*/) {
    // spec: the state derives from the transports, whose changes come in the same task (EmitTransportState)
  }

  void RTCPeerConnection::OnConnectionChange(PeerConnectionState newState) {
    AssertRunsOn(_factory->signalingThread());
    if (IsClosed()) {
      return;
    }
    {
      const std::scoped_lock lock(_connectionStatesMutex);
      if (newState == _lastConnectionState) {
        return;
      }
      _surfacedConnectionState.KeepShowing(IsBound(), _lastConnectionState);
      _lastConnectionState = newState;
    }
    // race: posted through the network thread to come after the transport changes that led to it
    _factory->workerThread()->PostTask([weak = weak_from_this(), newState]() {
      if (auto self = weak.lock()) {
        self->DeliverOnSignalingThread([connection = self.get(), newState]() {
          connection->EmitTransportStateChange({.connectionState = newState});
        });
      }
    });
  }

} // namespace python_webrtc
