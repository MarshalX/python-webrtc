//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_HELD_OPERATION_EVENTS_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_HELD_OPERATION_EVENTS_H_

#include <memory>
#include <mutex>
#include <utility>
#include <vector>

#include "rtc_peer_connection.h"

namespace python_webrtc {

  class RTCPeerConnection::HeldOperationEvents {
  public:
    HeldOperationEvents(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                        std::vector<std::shared_ptr<RTCIceTransport>> iceTransports,
                        const std::shared_ptr<RTCPeerConnection> &connection, bool holdGathering)
        : _connection(connection), _gatheringHeld(holdGathering) {
      connection->_heldTransportStates.Hold();
      if (holdGathering) {
        connection->_heldGathering.Hold();
      }
      for (auto &iceTransport : iceTransports) {
        if (!iceTransport->IsHeld()) {
          iceTransport->Hold();
          _iceTransports.push_back(std::move(iceTransport));
        }
      }
      for (const auto &transceiver : pc->GetTransceivers()) {
        auto track = MediaStreamTrack::registry().Find(transceiver->receiver()->track().get());
        if (track) {
          track->HoldEnded();
          _tracks.emplace_back(std::move(track));
        }
      }
    }

    ~HeldOperationEvents() { Release(); }

    HeldOperationEvents(const HeldOperationEvents &) = delete;
    HeldOperationEvents &operator=(const HeldOperationEvents &) = delete;

    void Release() {
      const std::scoped_lock lock(_mutex);
      for (const auto &track : _tracks) {
        track->ReleaseEnded();
      }
      _tracks.clear();
      for (const auto &iceTransport : _iceTransports) {
        iceTransport->Release();
      }
      _iceTransports.clear();
      if (auto connection = _connection.lock()) {
        connection->_heldTransportStates.Release();
        if (_gatheringHeld) {
          connection->_heldGathering.Release();
        }
      }
      _connection.reset();
    }

  private:
    std::mutex _mutex;
    std::vector<std::shared_ptr<MediaStreamTrack>> _tracks;
    std::vector<std::shared_ptr<RTCIceTransport>> _iceTransports;
    std::weak_ptr<RTCPeerConnection> _connection;
    bool _gatheringHeld;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_HELD_OPERATION_EVENTS_H_
