//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_REMOTE_STREAM_CHANGES_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_REMOTE_STREAM_CHANGES_H_

#include <map>
#include <set>
#include <string>
#include <vector>

#include <api/jsep.h>
#include <api/rtp_transceiver_interface.h>
#include <api/scoped_refptr.h>

namespace python_webrtc {

  class RemoteStreamChanges {
  public:
    using Transceivers = std::vector<webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>>;

    void StartOperation(const Transceivers &transceivers);

    void TrackFired(const webrtc::RtpTransceiverInterface *transceiver) { _fired.insert(transceiver); }

    Transceivers FinishOperation(const Transceivers &transceivers, const webrtc::SessionDescriptionInterface &remote);

  private:
    using StreamIds = std::vector<std::string>;

    std::map<const webrtc::RtpTransceiverInterface *, StreamIds> _before;
    std::set<const webrtc::RtpTransceiverInterface *> _fired;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_REMOTE_STREAM_CHANGES_H_
