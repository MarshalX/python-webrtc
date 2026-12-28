//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_DTLS_TRANSPORT_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_DTLS_TRANSPORT_H_

#include <functional>
#include <memory>
#include <mutex>
#include <vector>

#include <api/dtls_transport_interface.h>
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

#include "../enums/enums.h"
#include "../utils/binding.h"
#include "../utils/locked_function.h"
#include "../utils/native_object.h"
#include "../utils/surfaced.h"
#include "peer_connection_factory.h"
#include "registry.h"
#include "rtc_ice_transport.h"

namespace python_webrtc {

  class RTCDtlsTransport : public webrtc::DtlsTransportObserverInterface,
                           public NativeObject<RTCDtlsTransport>,
                           public Emitter<RTCDtlsTransport> {
  public:
    static constexpr const char *kName = "RTCDtlsTransport";

    explicit RTCDtlsTransport(std::shared_ptr<PeerConnectionFactory> factory,
                              webrtc::scoped_refptr<webrtc::DtlsTransportInterface> transport);

    ~RTCDtlsTransport() override;

    RTCDtlsTransport(const RTCDtlsTransport &) = delete;
    RTCDtlsTransport &operator=(const RTCDtlsTransport &) = delete;

    static void Init(pybind11::module &m);

    static Registry<RTCDtlsTransport, webrtc::DtlsTransportInterface> &registry();

    using Reader = std::function<webrtc::scoped_refptr<webrtc::DtlsTransportInterface>()>;

    static std::shared_ptr<RTCDtlsTransport> ReadAndWrapInOneTask(const std::shared_ptr<PeerConnectionFactory> &factory,
                                                                  const Reader &read);

    webrtc::scoped_refptr<webrtc::DtlsTransportInterface> transport() { return _transport; }

    void OnStateChange(webrtc::DtlsTransportInformation info) override RTC_RUN_ON(_factory->workerThread());

    void OnError(webrtc::RTCError error) override RTC_RUN_ON(_factory->workerThread());

    void OnPeerConnectionClosed();

    std::shared_ptr<RTCIceTransport> GetIceTransport();

    webrtc::DtlsTransportState GetState();

    std::vector<webrtc::Buffer> GetRemoteDerCertificates();

    void SurfaceState(webrtc::DtlsTransportState state);

    using StateEmitter = bool(webrtc::DtlsTransportState previous, webrtc::DtlsTransportState state);

    void SetStateEmitter(std::function<StateEmitter> emitter);

    webrtc::DtlsTransportState GetLiveState();

    void StateChanged(bool bound, webrtc::DtlsTransportState previous);

    void EmitStateChange(webrtc::DtlsTransportState state);

  private:
    void Stop() RTC_RUN_ON(_factory->workerThread());

    void Unobserve() RTC_RUN_ON(_factory->workerThread());

    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::DtlsTransportInterface> _transport;
    // libwebrtc: a DTLS transport runs over the same ICE transport for its whole life
    std::shared_ptr<RTCIceTransport> _iceTransport;

    bool _observing RTC_GUARDED_BY(_factory->workerThread()) = false;

    std::mutex _mutex;
    webrtc::DtlsTransportState _state RTC_GUARDED_BY(_mutex);
    Surfaced<webrtc::DtlsTransportState> _surfacedState;
    std::vector<webrtc::Buffer> _certificates RTC_GUARDED_BY(_mutex);
    LockedFunction<StateEmitter> _stateEmitter;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_DTLS_TRANSPORT_H_
