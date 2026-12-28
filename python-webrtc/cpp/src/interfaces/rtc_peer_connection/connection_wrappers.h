//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_CONNECTION_WRAPPERS_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_CONNECTION_WRAPPERS_H_

#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <type_traits>
#include <unordered_map>
#include <utility>
#include <vector>

#include <api/peer_connection_interface.h>
#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include "../../utils/libwebrtc_thread.h"
#include "../rtc_data_channel.h"
#include "../rtc_rtp_sender.h"
#include "../rtc_rtp_transceiver.h"
#include "../rtc_sctp_transport.h"

namespace python_webrtc {

  class PeerConnectionFactory;

  class ConnectionWrappers {
  public:
    template <typename T>
    struct Wrapped {
      std::shared_ptr<T> wrapper;
      bool added = false;
    };

    template <typename T, typename U>
    Wrapped<T> FindOrCreate(const std::shared_ptr<PeerConnectionFactory> &factory,
                            const webrtc::scoped_refptr<U> &object) {
      const TrackedLock lock(_mutex);
      auto &wrappers = Of<T>();
      auto it = wrappers.find(object.get());
      if (it != wrappers.end()) {
        return {.wrapper = it->second};
      }
      auto wrapper = T::registry().GetOrCreate(factory, object);
      wrappers[object.get()] = wrapper;
      return {.wrapper = std::move(wrapper), .added = true};
    }

    template <typename T, typename U>
    std::vector<std::shared_ptr<T>> KeepOnly(const std::shared_ptr<PeerConnectionFactory> &factory,
                                             const std::vector<webrtc::scoped_refptr<U>> &objects) {
      std::vector<std::shared_ptr<T>> result;
      ByObject<T, U> releasedAfterUnlock;
      const TrackedLock lock(_mutex);
      auto &wrappers = Of<T>();
      ByObject<T, U> current;
      for (const auto &object : objects) {
        auto it = wrappers.find(object.get());
        auto wrapper = it != wrappers.end() ? it->second : T::registry().GetOrCreate(factory, object);
        current[object.get()] = wrapper;
        result.push_back(std::move(wrapper));
      }
      releasedAfterUnlock = std::exchange(wrappers, std::move(current));
      return result;
    }

    std::vector<std::shared_ptr<RTCRtpSender>> Senders();

    void ForEachChannel(const std::function<void(RTCDataChannel &)> &call);

    void ForgetChannel(webrtc::DataChannelInterface *channel);

    using Replaced = bool;

    Replaced SetSctp(const std::shared_ptr<RTCSctpTransport> &sctp);

    using DtlsTransports = std::vector<std::shared_ptr<RTCDtlsTransport>>;
    using IceTransportsByMid = std::map<std::string, std::shared_ptr<RTCIceTransport>>;

    void SetTransports(DtlsTransports dtls, IceTransportsByMid iceByMid);

    DtlsTransports GetDtlsTransports();

    std::shared_ptr<RTCIceTransport> IceTransportByMid(const std::string &mid);

    void Release();

  private:
    template <typename T, typename U>
    using ByObject = std::unordered_map<U *, std::shared_ptr<T>>;

    template <typename T>
    auto &Of() RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex) {
      if constexpr (std::is_same_v<T, RTCRtpTransceiver>) {
        return _transceivers;
      } else if constexpr (std::is_same_v<T, RTCRtpSender>) {
        return _senders;
      } else if constexpr (std::is_same_v<T, RTCRtpReceiver>) {
        return _receivers;
      } else {
        static_assert(std::is_same_v<T, RTCDataChannel>);
        return _channels;
      }
    }

    std::mutex _mutex;
    ByObject<RTCRtpTransceiver, webrtc::RtpTransceiverInterface> _transceivers RTC_GUARDED_BY(_mutex);
    ByObject<RTCRtpSender, webrtc::RtpSenderInterface> _senders RTC_GUARDED_BY(_mutex);
    ByObject<RTCRtpReceiver, webrtc::RtpReceiverInterface> _receivers RTC_GUARDED_BY(_mutex);
    ByObject<RTCDataChannel, webrtc::DataChannelInterface> _channels RTC_GUARDED_BY(_mutex);
    std::shared_ptr<RTCSctpTransport> _sctp RTC_GUARDED_BY(_mutex);
    DtlsTransports _dtlsTransports RTC_GUARDED_BY(_mutex);
    // libwebrtc: its lookup by mid waits for the network thread, on every candidate
    IceTransportsByMid _iceTransportsByMid RTC_GUARDED_BY(_mutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_CONNECTION_WRAPPERS_H_
