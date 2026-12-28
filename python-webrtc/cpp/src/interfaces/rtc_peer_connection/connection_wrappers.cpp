//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "connection_wrappers.h"

namespace python_webrtc {

  std::vector<std::shared_ptr<RTCRtpSender>> ConnectionWrappers::Senders() {
    std::vector<std::shared_ptr<RTCRtpSender>> senders;
    const TrackedLock lock(_mutex);
    for (const auto &entry : _senders) {
      senders.push_back(entry.second);
    }
    for (const auto &entry : _transceivers) {
      senders.push_back(entry.second->GetSender());
    }
    return senders;
  }

  void ConnectionWrappers::ForEachChannel(const std::function<void(RTCDataChannel &)> &call) {
    const TrackedLock lock(_mutex);
    for (const auto &entry : _channels) {
      call(*entry.second);
    }
  }

  void ConnectionWrappers::ForgetChannel(webrtc::DataChannelInterface *channel) {
    std::shared_ptr<RTCDataChannel> releasedAfterUnlock;
    const TrackedLock lock(_mutex);
    auto it = _channels.find(channel);
    if (it != _channels.end()) {
      releasedAfterUnlock = std::move(it->second);
      _channels.erase(it);
    }
  }

  ConnectionWrappers::Replaced ConnectionWrappers::SetSctp(const std::shared_ptr<RTCSctpTransport> &sctp) {
    std::shared_ptr<RTCSctpTransport> releasedAfterUnlock;
    const TrackedLock lock(_mutex);
    if (_sctp == sctp) {
      return false;
    }
    releasedAfterUnlock = std::exchange(_sctp, sctp);
    return true;
  }

  void ConnectionWrappers::SetTransports(DtlsTransports dtls, IceTransportsByMid iceByMid) {
    const TrackedLock lock(_mutex);
    std::swap(_dtlsTransports, dtls);
    std::swap(_iceTransportsByMid, iceByMid);
  }

  ConnectionWrappers::DtlsTransports ConnectionWrappers::GetDtlsTransports() {
    const TrackedLock lock(_mutex);
    return _dtlsTransports;
  }

  std::shared_ptr<RTCIceTransport> ConnectionWrappers::IceTransportByMid(const std::string &mid) {
    const TrackedLock lock(_mutex);
    auto it = _iceTransportsByMid.find(mid);
    return it != _iceTransportsByMid.end() ? it->second : nullptr;
  }

  void ConnectionWrappers::Release() {
    struct {
      decltype(_transceivers) transceivers;
      decltype(_senders) senders;
      decltype(_receivers) receivers;
      decltype(_sctp) sctp;
      decltype(_channels) channels;
      decltype(_dtlsTransports) dtlsTransports;
    } releasedAfterUnlock;
    const TrackedLock lock(_mutex);
    std::swap(releasedAfterUnlock.channels, _channels);
    std::swap(releasedAfterUnlock.dtlsTransports, _dtlsTransports);
    std::swap(releasedAfterUnlock.transceivers, _transceivers);
    std::swap(releasedAfterUnlock.senders, _senders);
    std::swap(releasedAfterUnlock.receivers, _receivers);
    std::swap(releasedAfterUnlock.sctp, _sctp);
  }

} // namespace python_webrtc
