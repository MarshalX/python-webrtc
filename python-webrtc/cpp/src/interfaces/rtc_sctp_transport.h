//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_SCTP_TRANSPORT_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_SCTP_TRANSPORT_H_

#include <functional>
#include <memory>
#include <optional>

#include <api/sctp_transport_interface.h>
#include <rtc_base/thread_annotations.h>

#include "../enums/enums.h"
#include "../utils/binding.h"
#include "../utils/locked_function.h"
#include "../utils/native_object.h"
#include "../utils/surfaced.h"
#include "registry.h"
#include "rtc_dtls_transport.h"

namespace python_webrtc {

  class RTCSctpTransport : public webrtc::SctpTransportObserverInterface,
                           public NativeObject<RTCSctpTransport>,
                           public Emitter<RTCSctpTransport> {
  public:
    static constexpr const char *kName = "RTCSctpTransport";

    explicit RTCSctpTransport(std::shared_ptr<PeerConnectionFactory> factory,
                              webrtc::scoped_refptr<webrtc::SctpTransportInterface> transport);

    ~RTCSctpTransport() override;

    RTCSctpTransport(const RTCSctpTransport &) = delete;
    RTCSctpTransport &operator=(const RTCSctpTransport &) = delete;

    static void Init(pybind11::module &m);

    static Registry<RTCSctpTransport, webrtc::SctpTransportInterface> &registry();

    webrtc::scoped_refptr<webrtc::SctpTransportInterface> transport() { return _transport; }

    void OnStateChange(webrtc::SctpTransportInformation info) override RTC_RUN_ON(_factory->workerThread());

    void OnPeerConnectionClosed();

    std::shared_ptr<RTCDtlsTransport> GetTransport();

    webrtc::SctpTransportState GetState();

    std::optional<double> GetMaxMessageSize();

    void SetMaxMessageSizeGetter(std::function<std::optional<double>()> getter);

    std::optional<int> GetMaxChannels();

    void SurfaceState(webrtc::SctpTransportState state, std::optional<int> maxChannels);

  private:
    void Stop() RTC_RUN_ON(_factory->workerThread());

    webrtc::SctpTransportInformation Information();

    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::SctpTransportInterface> _transport;
    // libwebrtc: an SCTP transport runs over the same DTLS transport for its whole life
    std::shared_ptr<RTCDtlsTransport> _dtlsTransport;

    bool _observing RTC_GUARDED_BY(_factory->workerThread()) = false;
    webrtc::SctpTransportState _lastState RTC_GUARDED_BY(_factory->workerThread()) = webrtc::SctpTransportState::kNew;
    std::optional<int> _lastMaxChannels RTC_GUARDED_BY(_factory->workerThread());

    Surfaced<webrtc::SctpTransportState> _surfacedState;
    Surfaced<std::optional<int>> _surfacedMaxChannels;
    LockedFunction<std::optional<double>()> _maxMessageSizeGetter;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_SCTP_TRANSPORT_H_
