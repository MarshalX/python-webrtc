//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MODELS_PYTHON_WEBRTC_RTC_CONFIGURATION_H_
#define PYTHON_WEBRTC_MODELS_PYTHON_WEBRTC_RTC_CONFIGURATION_H_

#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <pybind11/pybind11.h>

#include <api/peer_connection_interface.h>

#include "../../enums/enums.h"
#include "rtc_certificate.h"

namespace python_webrtc {

  struct IceServerInit {
    std::vector<std::string> urls;
    std::optional<std::string> username;
    std::optional<std::string> credential;
  };

  struct ConfigurationInit {
    std::vector<IceServerInit> iceServers;
    webrtc::PeerConnectionInterface::IceTransportsType iceTransportPolicy =
        webrtc::PeerConnectionInterface::IceTransportsType::kAll;
    webrtc::PeerConnectionInterface::BundlePolicy bundlePolicy =
        webrtc::PeerConnectionInterface::BundlePolicy::kBundlePolicyBalanced;
    webrtc::PeerConnectionInterface::RtcpMuxPolicy rtcpMuxPolicy =
        webrtc::PeerConnectionInterface::RtcpMuxPolicy::kRtcpMuxPolicyRequire;
    int iceCandidatePoolSize = 0;
    std::optional<std::pair<int, int>> portRange;
    bool tcpListen = false;
    bool alwaysNegotiateDataChannels = false;
    // spec: cryptex (RFC 9335)
    webrtc::CryptoOptions::Srtp::CryptexPolicy rtpHeaderEncryptionPolicy =
        webrtc::CryptoOptions::Srtp::CryptexPolicy::kNegotiate;
    std::optional<std::vector<std::shared_ptr<RTCCertificate>>> certificates;

    [[nodiscard]] webrtc::PeerConnectionInterface::RTCConfiguration
    AppliedOnTopOf(webrtc::PeerConnectionInterface::RTCConfiguration configuration) const;

    static void Init(pybind11::module &m);
  };

  webrtc::PeerConnectionInterface::IceServers toIceServers(const std::vector<IceServerInit> &iceServers);

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MODELS_PYTHON_WEBRTC_RTC_CONFIGURATION_H_
