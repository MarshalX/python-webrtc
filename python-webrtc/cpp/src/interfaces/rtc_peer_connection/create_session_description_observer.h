//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_CREATE_SESSION_DESCRIPTION_OBSERVER_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_CREATE_SESSION_DESCRIPTION_OBSERVER_H_

#include <functional>
#include <memory>
#include <utility>

#include "../../utils/completion.h"
#include "rtc_peer_connection.h"

namespace webrtc {
  class RTCError;
}

namespace python_webrtc {

  class CreateSessionDescriptionObserver : public webrtc::CreateSessionDescriptionObserver {
  public:
    CreateSessionDescriptionObserver(std::weak_ptr<RTCPeerConnection> peerConnection, Completion completion,
                                     std::function<void(const RTCSessionDescription &)> onCreated = nullptr)
        : _peerConnection(std::move(peerConnection)), _completion(std::move(completion)),
          _onCreated(std::move(onCreated)) {}

    void OnSuccess(webrtc::SessionDescriptionInterface *description) override;

    void OnFailure(webrtc::RTCError error) override;

  private:
    std::weak_ptr<RTCPeerConnection> _peerConnection;
    Completion _completion;
    std::function<void(const RTCSessionDescription &)> _onCreated;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_CREATE_SESSION_DESCRIPTION_OBSERVER_H_
