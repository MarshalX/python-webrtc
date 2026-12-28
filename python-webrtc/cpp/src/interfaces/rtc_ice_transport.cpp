//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_ice_transport.h"

#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <utility>

#include <pybind11/stl.h>

#include "../utils/fork.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"
#include "../utils/parking.h"
#include "../utils/waitable_lock.h"

namespace python_webrtc {

  RTCIceTransport::RTCIceTransport(std::shared_ptr<PeerConnectionFactory> factory,
                                   webrtc::scoped_refptr<webrtc::IceTransportInterface> transport)
      : _factory(std::move(factory)), _transport(std::move(transport)) {
    BlockingCallOn(_factory->workerThread(), [this]() RTC_RUN_ON(_factory->workerThread()) {
      auto *internal = _transport->internal();
      if (internal) {
        // libwebrtc: state changes can't be unsubscribed from, so the destructor disarms the guards
        auto onState = [this](webrtc::IceTransportInternal *transport) {
          AssertRunsOn(_factory->workerThread());
          OnStateChanged(transport);
        };
        auto onGatheringState = [this](webrtc::IceTransportInternal *transport) {
          AssertRunsOn(_factory->workerThread());
          OnGatheringStateChanged(transport);
        };
        internal->SubscribeIceTransportStateChanged(this, Guard(onState));
        internal->AddGatheringStateCallback(this, Guard(onGatheringState));
        _subscribed = internal;
        _mid = internal->transport_name();
      }
      TakeSnapshot(Pin::kNone);
    });
    _surfacedPair.ShowUntilFirstEvent(std::nullopt);
  }

  RTCIceTransport::~RTCIceTransport() {
    Disarm();
    BlockingCallOn(_factory->workerThread(), [this]() RTC_RUN_ON(_factory->workerThread()) {
      // libwebrtc: a cleared ICE transport has no internal one, which its owner deletes with its callbacks
      if (_subscribed && _transport->internal() == _subscribed) {
        _subscribed->RemoveGatheringStateCallback(this);
      }
      if (_standalone) {
        // race: freed on the network thread, before the factory whose network manager it shares
        _transport = nullptr;
        _standalone = nullptr;
      }
    });

    _transport = nullptr;
  }

  void RTCIceTransport::Init(pybind11::module &m) {
    DefineBinding(pybind11::class_<RTCIceTransport, Binding, std::shared_ptr<RTCIceTransport>>(m, "RTCIceTransport"))
        .def_property_readonly("_id", &RTCIceTransport::Id)
        .def(pybind11::init(
            nogil_factory(+[]() { return CreateStandalone(PeerConnectionFactory::GetOrCreateDefault()); })))
        .def_property_readonly("component", nogil_fn(&RTCIceTransport::GetComponent))
        .def_property_readonly("gatheringState", nogil_fn(&RTCIceTransport::GetGatheringState))
        .def_property_readonly("role", nogil_fn(&RTCIceTransport::GetRole))
        .def_property_readonly("state", nogil_fn(&RTCIceTransport::GetState))
        .def("getSelectedCandidatePair", &RTCIceTransport::GetSelectedCandidatePair, nogil())
        .def("getLocalCandidates", &RTCIceTransport::GetLocalCandidates, nogil())
        .def("getRemoteCandidates", &RTCIceTransport::GetRemoteCandidates, nogil())
        .def("getLocalParameters", &RTCIceTransport::GetLocalParameters, nogil())
        .def("getRemoteParameters", &RTCIceTransport::GetRemoteParameters, nogil())
        .def("gather", &RTCIceTransport::Gather, nogil(), pybind11::arg("policy"), pybind11::arg("iceServers"))
        .def("start", &RTCIceTransport::Start, nogil(), pybind11::arg("usernameFragment"), pybind11::arg("password"),
             pybind11::arg("role"))
        .def("addRemoteCandidate", &RTCIceTransport::AddStandaloneRemoteCandidate, nogil(), pybind11::arg("candidate"),
             pybind11::arg("sdpMid"), pybind11::arg("sdpMLineIndex"), pybind11::arg("usernameFragment"))
        .def("stop", &RTCIceTransport::StopStandalone, nogil())
        .def_property_readonly("_standalone", &RTCIceTransport::IsStandalone)
        .def_property_readonly("_stopped", nogil_fn(&RTCIceTransport::Stopped))
        .def("_surfaceState", &RTCIceTransport::SurfaceState, nogil(), pybind11::arg("state"))
        .def("_surfaceSelectedPair", &RTCIceTransport::SurfaceSelectedPair, nogil(), pybind11::arg("pair"))
        .def("_surfaceGatheringState", &RTCIceTransport::SurfaceGatheringState, nogil(), pybind11::arg("state"))
        .def("_surfaceCandidate", &RTCIceTransport::SurfaceLocalCandidate, nogil());
  }

  Registry<RTCIceTransport, webrtc::IceTransportInterface> &RTCIceTransport::registry() {
    static ForkLocal<Registry<RTCIceTransport, webrtc::IceTransportInterface>> registry;
    return registry.Get();
  }

  RTCIceTransport::StateChange RTCIceTransport::TakeSnapshot(Pin pin) {
    WaitableLock lock(_mutex);
    StateChange change{.previousState = _state,
                       .state = _state,
                       .previousGatheringState = _gatheringState,
                       .gatheringState = _gatheringState};
    if (_stopped || _connectionClosed || _dropped) {
      return change;
    }
    auto state = webrtc::IceTransportState::kClosed;
    auto gatheringState = webrtc::IceGatheringState::kIceGatheringComplete;
    auto *internal = _transport->internal();
    if (internal != nullptr) {
      _component = internal->component() == 1 ? RTCIceComponent::kRtp : RTCIceComponent::kRtcp;
      _role = internal->GetIceRole();
      state = internal->GetIceTransportState();
      const bool startedWithCandidates = _remoteParameters && !_remoteCandidates.empty();
      if (_standalone && state == webrtc::IceTransportState::kNew && startedWithCandidates) {
        // spec: it's checking from then on, even before it has local candidates to check them with
        state = webrtc::IceTransportState::kChecking;
      }
      gatheringState = internal->gathering_state();
    }

    if (pin == Pin::kState && state != _state) {
      _surfacedState.KeepShowing(IsBound(), _state);
    }
    if (pin == Pin::kGatheringState && gatheringState != _gatheringState) {
      _surfacedGatheringState.KeepShowing(IsBound(), _gatheringState);
    }
    _state = state;
    _gatheringState = gatheringState;

    change.state = _state;
    change.gatheringState = _gatheringState;
    lock.Unlock();

    if (pin == Pin::kGatheringState && change.gatheringState != change.previousGatheringState) {
      Parking::StopHereIfHeld("ice.gatheringstatechange");
    }
    return change;
  }

  void RTCIceTransport::OnRTCDtlsTransportStopped() {
    webrtc::IceTransportState previous{};
    {
      const std::scoped_lock lock(_mutex);
      previous = _state;
      // libwebrtc: ICE outlives a DTLS session the remote peer ended
      if (_transport->internal() != nullptr) {
        return;
      }
      if (previous != webrtc::IceTransportState::kClosed) {
        _surfacedState.KeepShowing(IsBound(), previous);
      }
      _state = webrtc::IceTransportState::kClosed;
    }
    if (previous != webrtc::IceTransportState::kClosed) {
      Parking::StopHereIfHeld("ice.closed");
      EmitState(previous, webrtc::IceTransportState::kClosed);
    }
  }

  void RTCIceTransport::OnDropped() {
    webrtc::IceTransportState previous{};
    {
      const std::scoped_lock lock(_mutex);
      previous = _state;
      if (previous != webrtc::IceTransportState::kClosed) {
        _surfacedState.KeepShowing(IsBound(), previous);
      }
      _state = webrtc::IceTransportState::kClosed;
      _dropped = true;
    }
    if (previous != webrtc::IceTransportState::kClosed) {
      Parking::StopHereIfHeld("ice.closed");
      EmitState(previous, webrtc::IceTransportState::kClosed);
    }
  }

  void RTCIceTransport::OnPeerConnectionClosed() {
    Unbind();
    {
      const std::scoped_lock lock(_mutex);
      _gatheringState = _surfacedGatheringState.ShownOr(_gatheringState);
      _state = webrtc::IceTransportState::kClosed;
      _connectionClosed = true;
    }
    _surfacedState.Clear();
    _surfacedGatheringState.Clear();
    _surfacedPair.Clear();
  }

  void RTCIceTransport::OnStateChanged(webrtc::IceTransportInternal * /*unused*/) {
    auto change = TakeSnapshot(Pin::kState);
    if (change.state == change.previousState) {
      return;
    }
    const bool shownByPythonCall = _standalone && change.state == webrtc::IceTransportState::kChecking;
    if (shownByPythonCall) {
      _surfacedState.Show(change.state);
      return;
    }
    if (_standalone) {
      EmitSelectedPairIfChanged();
    }
    EmitState(change.previousState, change.state);
  }

  void RTCIceTransport::EmitState(webrtc::IceTransportState previous, webrtc::IceTransportState state) {
    if (state == webrtc::IceTransportState::kFailed || state == webrtc::IceTransportState::kClosed) {
      const std::scoped_lock lock(_mutex);
      _selectedPair.reset();
    }
    auto emitter = _stateEmitter.Get();
    if (emitter && emitter(previous, state)) {
      return;
    }
    _surfacedState.KeepShowing(IsBound(), previous);
    Emit("statechange", state);
  }

  void RTCIceTransport::OnGatheringStateChanged(webrtc::IceTransportInternal * /*unused*/) {
    auto change = TakeSnapshot(Pin::kGatheringState);
    auto current = change.gatheringState;
    if (current == change.previousGatheringState) {
      return;
    }
    const bool completed = current == webrtc::IceGatheringState::kIceGatheringComplete;
    const bool emittedByConnection = completed && !_standalone;
    const bool startedByPythonCall = !completed && _standalone;
    if (emittedByConnection || startedByPythonCall) {
      return;
    }
    if (completed) {
      Emit("icecandidate", std::optional<IceCandidateInit>());
    }
    Emit("gatheringstatechange", current);
  }

  RTCIceComponent RTCIceTransport::GetComponent() {
    const std::scoped_lock lock(_mutex);
    return _component;
  }

  webrtc::IceGatheringState RTCIceTransport::GetGatheringState() {
    webrtc::IceGatheringState state{};
    {
      const std::scoped_lock lock(_mutex);
      state = _gatheringState;
    }
    return _surfacedGatheringState.Read(IsBound(), [state]() { return state; });
  }

  webrtc::IceRole RTCIceTransport::GetRole() {
    {
      const std::scoped_lock lock(_mutex);
      if (!_roleKnown) {
        return webrtc::IceRole::ICEROLE_UNKNOWN;
      }
    }
    auto role = BlockingCallOn(_factory->workerThread(), [this]() {
      auto *internal = _transport ? _transport->internal() : nullptr;
      return internal ? internal->GetIceRole() : webrtc::IceRole::ICEROLE_UNKNOWN;
    });
    const std::scoped_lock lock(_mutex);
    const bool closed = role == webrtc::IceRole::ICEROLE_UNKNOWN;
    if (!closed) {
      _role = role;
    }
    return _role;
  }

  void RTCIceTransport::SetRoleKnown() {
    const std::scoped_lock lock(_mutex);
    _roleKnown = true;
  }

  webrtc::IceTransportState RTCIceTransport::GetState() {
    webrtc::IceTransportState state{};
    {
      const std::scoped_lock lock(_mutex);
      state = _state;
    }
    return _surfacedState.Read(IsBound(), [state]() { return state; });
  }

  void RTCIceTransport::SetStateEmitter(std::function<StateEmitter> emitter) {
    _stateEmitter.Set(std::move(emitter));
  }

  webrtc::IceTransportState RTCIceTransport::GetLiveState() {
    const std::scoped_lock lock(_mutex);
    return _state;
  }

  void RTCIceTransport::StateChanged(bool bound, webrtc::IceTransportState previous) {
    _surfacedState.KeepShowing(bound, previous);
  }

  void RTCIceTransport::EmitStateChange(webrtc::IceTransportState state) {
    Emit("statechange", state);
  }

  std::optional<IceCredentials> RTCIceTransport::GetLocalParameters() {
    const std::scoped_lock lock(_mutex);
    return _localParameters;
  }

  std::optional<IceCredentials> RTCIceTransport::GetRemoteParameters() {
    const std::scoped_lock lock(_mutex);
    return _remoteParameters;
  }

  void RTCIceTransport::SetLocalParameters(std::optional<IceCredentials> parameters) {
    const std::scoped_lock lock(_mutex);
    _localParameters = std::move(parameters);
  }

  void RTCIceTransport::SetRemoteParameters(std::optional<IceCredentials> parameters) {
    const std::scoped_lock lock(_mutex);
    _remoteParameters = std::move(parameters);
  }

  void RTCIceTransport::ShowNewThenEmitGathering() {
    {
      const std::scoped_lock lock(_mutex);
      if (_gatheringState == webrtc::IceGatheringState::kIceGatheringNew) {
        return;
      }
    }
    // libwebrtc: a description's transport starts gathering before its wrapper exists
    _surfacedGatheringState.Show(webrtc::IceGatheringState::kIceGatheringNew);
    Emit("gatheringstatechange", webrtc::IceGatheringState::kIceGatheringGathering);
  }

  void RTCIceTransport::EmitGatheringComplete() {
    Emit("gatheringstatechange", webrtc::IceGatheringState::kIceGatheringComplete);
  }

  void RTCIceTransport::SurfaceState(webrtc::IceTransportState state) {
    _surfacedState.Show(state);
    if (state == webrtc::IceTransportState::kFailed || state == webrtc::IceTransportState::kClosed) {
      _surfacedPair.Show(std::nullopt);
    }
  }

  void RTCIceTransport::SurfaceGatheringState(webrtc::IceGatheringState state) {
    _surfacedGatheringState.Show(state);
  }

} // namespace python_webrtc
