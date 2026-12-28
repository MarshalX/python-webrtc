//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MODELS_PYTHON_WEBRTC_RTC_ICE_CANDIDATE_H_
#define PYTHON_WEBRTC_MODELS_PYTHON_WEBRTC_RTC_ICE_CANDIDATE_H_

#include <optional>
#include <string>

#include <pybind11/pybind11.h>

#include <api/jsep.h>

namespace python_webrtc {

  struct IceCandidateInit {
    explicit IceCandidateInit(const webrtc::IceCandidate &candidate);

    // spec: an empty candidate is the end of candidates of a media section
    IceCandidateInit(std::string sdpMid, int sdpMLineIndex, std::optional<std::string> usernameFragment);

    std::string candidate;
    std::string sdpMid;
    int sdpMLineIndex;
    std::optional<std::string> usernameFragment;
    std::optional<std::string> url;
    std::optional<std::string> relayProtocol;
  };

  struct IceCandidatePair {
    IceCandidateInit local;
    IceCandidateInit remote;
    bool remoteIsPeerReflexive = false;
  };

  struct IceCredentials {
    std::string usernameFragment;
    std::string password;

    bool operator==(const IceCredentials &) const = default;
  };

  class RTCIceCandidate {
  public:
    static void Init(pybind11::module &m);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MODELS_PYTHON_WEBRTC_RTC_ICE_CANDIDATE_H_
