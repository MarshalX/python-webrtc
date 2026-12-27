//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_SFRAME_PACKETIZATION_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_SFRAME_PACKETIZATION_H_

#include <api/peer_connection_interface.h>
#include <api/scoped_refptr.h>

namespace python_webrtc {

  bool needsRawPacketization(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc);

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_SFRAME_PACKETIZATION_H_
