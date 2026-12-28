//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_dtls_transport.h"

#include <pybind11/stl.h>

#include "../exceptions.h"
#include "../utils/buffer.h"
#include "../utils/fork.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"
#include "../utils/parking.h"

namespace python_webrtc {

  namespace {

    std::vector<webrtc::Buffer> copyCertificates(const webrtc::DtlsTransportInformation &information) {
      const auto *certificates = information.remote_ssl_certificates();
      if (certificates != nullptr) {
        auto size = certificates->GetSize();

        auto derCertificates = std::vector<webrtc::Buffer>();
        derCertificates.reserve(size);

        for (unsigned long i = 0; i < size; ++i) {
          webrtc::Buffer buffer;
          certificates->Get(i).ToDER(&buffer);
          derCertificates.emplace_back(std::move(buffer));
        }

        return derCertificates;
      }

      return {};
    }

  } // namespace

  RTCDtlsTransport::RTCDtlsTransport(std::shared_ptr<PeerConnectionFactory> factory,
                                     webrtc::scoped_refptr<webrtc::DtlsTransportInterface> transport)
      : _factory(std::move(factory)), _transport(std::move(transport)) {
    _iceTransport = RTCIceTransport::registry().GetOrCreate(_factory, _transport->ice_transport());

    BlockingCallOn(_factory->workerThread(), [this]() RTC_RUN_ON(_factory->workerThread()) {
      _transport->RegisterObserver(this);
      registry().SetObserver(_transport.get(), this);
      _observing = true;

      auto information = _transport->Information();
      {
        const std::scoped_lock lock(_mutex);
        _state = information.state();
        _certificates = copyCertificates(information);
      }

      if (information.state() == webrtc::DtlsTransportState::kClosed) {
        Stop();
      }
    });
  }

  RTCDtlsTransport::~RTCDtlsTransport() {
    // race: callbacks run on the network thread, so none is running or starts once this returns
    BlockingCallOn(_factory->workerThread(), [this]() RTC_RUN_ON(_factory->workerThread()) { Unobserve(); });

    _iceTransport = nullptr;
    _transport = nullptr;
  }

  void RTCDtlsTransport::Init(pybind11::module &m) {
    DefineBinding(pybind11::class_<RTCDtlsTransport, Binding, std::shared_ptr<RTCDtlsTransport>>(m, "RTCDtlsTransport"))
        .def_property_readonly("_id", &RTCDtlsTransport::Id)
        .def_property_readonly("iceTransport", nogil_fn(&RTCDtlsTransport::GetIceTransport))
        .def_property_readonly("state", nogil_fn(&RTCDtlsTransport::GetState))
        .def("getRemoteCertificates",
             [](RTCDtlsTransport &self) {
               pybind11::list certificates;
               for (const auto &certificate : self.GetRemoteDerCertificates()) {
                 certificates.append(Bytes(certificate.data(), certificate.size()));
               }
               return certificates;
             })
        .def("_surfaceState", &RTCDtlsTransport::SurfaceState, nogil(), pybind11::arg("state"));
  }

  Registry<RTCDtlsTransport, webrtc::DtlsTransportInterface> &RTCDtlsTransport::registry() {
    static ForkLocal<Registry<RTCDtlsTransport, webrtc::DtlsTransportInterface>> registry;
    return registry.Get();
  }

  std::shared_ptr<RTCDtlsTransport>
  RTCDtlsTransport::ReadAndWrapInOneTask(const std::shared_ptr<PeerConnectionFactory> &factory, const Reader &read) {
    return BlockingCallOn(factory->signalingThread(), [&]() {
      auto transport = read();
      Parking::StopHereIfHeld("transport.read");
      return registry().GetOrCreate(factory, transport);
    });
  }

  void RTCDtlsTransport::OnStateChange(webrtc::DtlsTransportInformation information) {
    AssertRunsOn(_factory->workerThread());
    bool changed = false;
    webrtc::DtlsTransportState previous{};
    {
      const std::scoped_lock lock(_mutex);
      previous = _state;
      changed = _state != information.state();
      if (changed) {
        _surfacedState.KeepShowing(IsBound(), previous);
      }
      _state = information.state();
      _certificates = copyCertificates(information);
    }

    if (changed) {
      Parking::StopHereIfHeld("dtls.statechange");
      if (information.state() == webrtc::DtlsTransportState::kFailed) {
        // libwebrtc: it tells no more than that the handshake failed
        webrtc::RTCError error(webrtc::RTCErrorType::OPERATION_ERROR_WITH_DATA, "The DTLS transport failed");
        error.set_error_detail(webrtc::RTCErrorDetailType::DTLS_FAILURE);
        Emit("error", RTCCallbackException(std::move(error)));
      }
      auto emitter = _stateEmitter.Get();
      if (!emitter || !emitter(previous, information.state())) {
        _surfacedState.KeepShowing(IsBound(), previous);
        Emit("statechange", information.state());
      }
    }

    if (information.state() == webrtc::DtlsTransportState::kClosed) {
      Stop();
    }
  }

  void RTCDtlsTransport::OnError(webrtc::RTCError rtcError) {
    AssertRunsOn(_factory->workerThread());
    Emit("error", RTCCallbackException(std::move(rtcError)));
  }

  void RTCDtlsTransport::Unobserve() {
    const bool stillTheObserver = _observing && registry().TakeObserver(_transport.get(), this);
    if (stillTheObserver) {
      _transport->UnregisterObserver();
    }
    _observing = false;
  }

  void RTCDtlsTransport::Stop() {
    Unobserve();
    _iceTransport->OnRTCDtlsTransportStopped();
  }

  void RTCDtlsTransport::OnPeerConnectionClosed() {
    Unbind();
    _surfacedState.Clear();
  }

  std::shared_ptr<RTCIceTransport> RTCDtlsTransport::GetIceTransport() {
    return _iceTransport;
  }

  webrtc::DtlsTransportState RTCDtlsTransport::GetState() {
    webrtc::DtlsTransportState state{};
    {
      const std::scoped_lock lock(_mutex);
      state = _state;
    }
    return _surfacedState.Read(IsBound(), [state]() { return state; });
  }

  std::vector<webrtc::Buffer> RTCDtlsTransport::GetRemoteDerCertificates() {
    const std::scoped_lock lock(_mutex);
    std::vector<webrtc::Buffer> certificates;
    certificates.reserve(_certificates.size());
    for (const auto &certificate : _certificates) {
      certificates.emplace_back(certificate.data(), certificate.size());
    }
    return certificates;
  }

  void RTCDtlsTransport::SurfaceState(webrtc::DtlsTransportState state) {
    _surfacedState.Show(state);
  }

  void RTCDtlsTransport::SetStateEmitter(std::function<StateEmitter> emitter) {
    _stateEmitter.Set(std::move(emitter));
  }

  webrtc::DtlsTransportState RTCDtlsTransport::GetLiveState() {
    const std::scoped_lock lock(_mutex);
    return _state;
  }

  void RTCDtlsTransport::StateChanged(bool bound, webrtc::DtlsTransportState previous) {
    _surfacedState.KeepShowing(bound, previous);
  }

  void RTCDtlsTransport::EmitStateChange(webrtc::DtlsTransportState state) {
    Emit("statechange", state);
  }

} // namespace python_webrtc
