//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_sctp_transport.h"
#include "../utils/fork.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"
#include "../utils/parking.h"

namespace python_webrtc {

  RTCSctpTransport::RTCSctpTransport(std::shared_ptr<PeerConnectionFactory> factory,
                                     webrtc::scoped_refptr<webrtc::SctpTransportInterface> transport)
      : _factory(std::move(factory)), _transport(std::move(transport)) {
    webrtc::scoped_refptr<webrtc::DtlsTransportInterface> dtlsTransport;
    BlockingCallOn(_factory->workerThread(), [this, &dtlsTransport]() RTC_RUN_ON(_factory->workerThread()) {
      dtlsTransport = _transport->dtls_transport();
      _transport->RegisterObserver(this);
      registry().SetObserver(_transport.get(), this);
      _observing = true;
      const auto information = _transport->Information();
      _lastState = information.state();
      _lastMaxChannels = information.MaxChannels();
      _surfacedState.ShowUntilFirstEvent(_lastState);
      _surfacedMaxChannels.ShowUntilFirstEvent(_lastMaxChannels);

      if (_lastState == webrtc::SctpTransportState::kClosed) {
        Stop();
      }
    });

    _dtlsTransport = RTCDtlsTransport::registry().GetOrCreate(_factory, dtlsTransport);
  }

  RTCSctpTransport::~RTCSctpTransport() {
    BlockingCallOn(_factory->workerThread(), [this]() RTC_RUN_ON(_factory->workerThread()) { Stop(); });

    _dtlsTransport = nullptr;
    _transport = nullptr;
  }

  void RTCSctpTransport::Init(pybind11::module &m) {
    DefineBinding(pybind11::class_<RTCSctpTransport, Binding, std::shared_ptr<RTCSctpTransport>>(m, "RTCSctpTransport"))
        .def_property_readonly("_id", &RTCSctpTransport::Id)
        .def_property_readonly("transport", nogil_fn(&RTCSctpTransport::GetTransport))
        .def_property_readonly("state", nogil_fn(&RTCSctpTransport::GetState))
        .def_property_readonly("maxMessageSize", nogil_fn(&RTCSctpTransport::GetMaxMessageSize))
        .def_property_readonly("maxChannels", nogil_fn(&RTCSctpTransport::GetMaxChannels))
        .def("_surfaceState", &RTCSctpTransport::SurfaceState, nogil(), pybind11::arg("state"),
             pybind11::arg("maxChannels"));
  }

  Registry<RTCSctpTransport, webrtc::SctpTransportInterface> &RTCSctpTransport::registry() {
    static ForkLocal<Registry<RTCSctpTransport, webrtc::SctpTransportInterface>> registry;
    return registry.Get();
  }

  void RTCSctpTransport::Stop() {
    const bool stillTheObserver = _observing && registry().TakeObserver(_transport.get(), this);
    if (stillTheObserver) {
      _transport->UnregisterObserver();
    }
    _observing = false;
  }

  void RTCSctpTransport::OnStateChange(webrtc::SctpTransportInformation info) {
    AssertRunsOn(_factory->workerThread());
    if (info.state() != _lastState) {
      _surfacedState.KeepShowing(IsBound(), _lastState);
      _surfacedMaxChannels.KeepShowing(IsBound(), _lastMaxChannels);
      _lastState = info.state();
      _lastMaxChannels = info.MaxChannels();
      if (info.state() == webrtc::SctpTransportState::kConnected) {
        Parking::StopHereIfHeld("sctp.connected");
      }
      Emit("statechange", info.state(), info.MaxChannels());
    }

    if (info.state() == webrtc::SctpTransportState::kClosed) {
      Stop();
    }
  }

  void RTCSctpTransport::OnPeerConnectionClosed() {
    Unbind();
    _surfacedState.Clear();
    _surfacedMaxChannels.Clear();
  }

  std::shared_ptr<RTCDtlsTransport> RTCSctpTransport::GetTransport() {
    return _dtlsTransport;
  }

  webrtc::SctpTransportInformation RTCSctpTransport::Information() {
    // libwebrtc: the network thread owns the information
    return BlockingCallOn(_factory->workerThread(), [this]() { return _transport->Information(); });
  }

  webrtc::SctpTransportState RTCSctpTransport::GetState() {
    return _surfacedState.Read(IsBound(), [this]() { return Information().state(); });
  }

  void RTCSctpTransport::SurfaceState(webrtc::SctpTransportState state, std::optional<int> maxChannels) {
    _surfacedState.Show(state);
    _surfacedMaxChannels.Show(maxChannels);
  }

  std::optional<double> RTCSctpTransport::GetMaxMessageSize() {
    auto getter = _maxMessageSizeGetter.Get();
    return getter ? getter() : Information().MaxMessageSize();
  }

  void RTCSctpTransport::SetMaxMessageSizeGetter(std::function<std::optional<double>()> getter) {
    _maxMessageSizeGetter.Set(std::move(getter));
  }

  std::optional<int> RTCSctpTransport::GetMaxChannels() {
    auto state = GetState();
    const bool notConnectedYet =
        state == webrtc::SctpTransportState::kNew || state == webrtc::SctpTransportState::kConnecting;
    if (notConnectedYet) {
      return {};
    }
    return _surfacedMaxChannels.Read(IsBound(), [this]() { return Information().MaxChannels(); });
  }

} // namespace python_webrtc
