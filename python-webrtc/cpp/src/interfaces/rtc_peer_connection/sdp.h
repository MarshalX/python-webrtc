//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_SDP_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_SDP_H_

#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <variant>
#include <vector>

#include <api/candidate.h>
#include <api/jsep.h>
#include <api/rtc_error.h>

#include "../../exceptions.h"
#include "../../models/python_webrtc/rtc_ice_candidate.h"
#include "../../models/python_webrtc/rtc_session_description.h"

namespace python_webrtc {

  // spec: a remote TCP candidate on a port Fetch blocks is ignored (https://fetch.spec.whatwg.org/#bad-port)
  bool isBlockedCandidate(const webrtc::Candidate &candidate);

  void removeBlockedCandidates(webrtc::SessionDescriptionInterface &description);

  template <typename T>
  using ParsedOrError = std::variant<std::unique_ptr<T>, RTCCallbackException>;

  ParsedOrError<webrtc::SessionDescriptionInterface> parseDescription(const RTCSessionDescriptionInit &init);

  ParsedOrError<webrtc::IceCandidate> parseCandidate(const std::string &candidate, const std::string &sdpMid,
                                                     int sdpMLineIndex);

  // spec: any change to a created description is rejected; browsers, as here, check only the first fingerprint
  bool fingerprintChanged(std::string_view created, std::string_view sdp);

  std::vector<IceCandidateInit> endOfCandidatesPerTransport(const webrtc::SessionDescriptionInterface *description);

  std::string addEndOfCandidates(const std::string &sdp, const std::set<std::string> *onlyMids = nullptr);

  webrtc::RTCError noRemoteDescriptionError();

  struct CandidateSection {
    std::optional<std::string> sdpMid;
    std::optional<int> sdpMLineIndex;
    std::optional<std::string> usernameFragment;
  };

  webrtc::RTCErrorOr<std::set<std::string>> midsOfCandidate(const webrtc::SessionDescriptionInterface *remote,
                                                            const CandidateSection &section);

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_SDP_H_
