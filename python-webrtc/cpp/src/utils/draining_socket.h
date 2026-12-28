//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_DRAINING_SOCKET_H_
#define PYTHON_WEBRTC_UTILS_DRAINING_SOCKET_H_

#include <rtc_base/buffer.h>
#include <rtc_base/socket.h>

namespace python_webrtc {

  class NetworkSocketServer;

  webrtc::Socket *CreateDrainingSocket(NetworkSocketServer &server, webrtc::Socket *socket,
                                       webrtc::Buffer &sharedBuffer, int receiveBuffer);

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_DRAINING_SOCKET_H_
