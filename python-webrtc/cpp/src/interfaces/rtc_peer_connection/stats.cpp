//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <map>
#include <string>

#include "../../utils/libwebrtc_thread.h"
#include "../peer_connection_factory.h"
#include "stats_collector_callback.h"

namespace python_webrtc {

  namespace {

    std::map<std::string, std::string>
    remoteTrackIdsByMid(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
      std::map<std::string, std::string> ids;
      for (const auto &transceiver : pc->GetTransceivers()) {
        if (auto mid = transceiver->mid()) {
          ids.emplace(std::move(*mid), transceiver->receiver()->track()->id());
        }
      }
      return ids;
    }

  } // namespace

  webrtc::scoped_refptr<webrtc::PeerConnectionInterface>
  RTCPeerConnection::StatsConnectionOrFail(Completion &completion) {
    auto pc = openOrClosedConnection();
    if (!pc) {
      completion.Fail(RTCCallbackException(closedError("getStats")));
    }
    return pc;
  }

  void RTCPeerConnection::GetStats(std::shared_ptr<Mailbox> mailbox, uint64_t token) {
    Completion completion(std::move(mailbox), token);
    if (auto pc = StatsConnectionOrFail(completion)) {
      BlockingCallOn(_factory->signalingThread(), [&]() {
        pc->ClearStatsCache();
        pc->GetStats(
            webrtc::make_ref_counted<StatsCollectorCallback>(std::move(completion), remoteTrackIdsByMid(pc)).get());
      });
    }
  }

  void RTCPeerConnection::CollectStats(const webrtc::scoped_refptr<webrtc::RtpSenderInterface> &sender,
                                       Completion completion) {
    if (auto pc = StatsConnectionOrFail(completion)) {
      BlockingCallOn(_factory->signalingThread(), [&]() {
        pc->ClearStatsCache();
        pc->GetStats(sender, webrtc::make_ref_counted<StatsCollectorCallback>(std::move(completion)));
      });
    }
  }

  void RTCPeerConnection::CollectStats(const webrtc::scoped_refptr<webrtc::RtpReceiverInterface> &receiver,
                                       Completion completion) {
    if (auto pc = StatsConnectionOrFail(completion)) {
      BlockingCallOn(_factory->signalingThread(), [&]() {
        pc->ClearStatsCache();
        pc->GetStats(receiver,
                     webrtc::make_ref_counted<StatsCollectorCallback>(std::move(completion), remoteTrackIdsByMid(pc)));
      });
    }
  }

} // namespace python_webrtc
