//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_STATS_COLLECTOR_CALLBACK_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_STATS_COLLECTOR_CALLBACK_H_

#include <map>
#include <memory>
#include <string>
#include <utility>

#include <api/stats/rtc_stats_collector_callback.h>
#include <api/stats/rtc_stats_report.h>
#include <api/stats/rtcstats_objects.h>

#include "../../utils/completion.h"
#include "../../utils/text.h"
#include "stats_json.h"

namespace python_webrtc {

  class StatsCollectorCallback : public webrtc::RTCStatsCollectorCallback {
  public:
    // libwebrtc: it drops trackIdentifier once a transceiver stops
    explicit StatsCollectorCallback(Completion completion, std::map<std::string, std::string> remoteTrackIdsByMid = {})
        : _completion(std::move(completion)), _remoteTrackIdsByMid(std::move(remoteTrackIdsByMid)) {}

    void OnStatsDelivered(const webrtc::scoped_refptr<const webrtc::RTCStatsReport> &report) override {
      webrtc::scoped_refptr<webrtc::RTCStatsReport> completed;
      for (const auto *inbound : report->GetStatsOfType<webrtc::RTCInboundRtpStreamStats>()) {
        const auto trackId = inbound->mid ? _remoteTrackIdsByMid.find(*inbound->mid) : _remoteTrackIdsByMid.end();
        if (inbound->track_identifier || trackId == _remoteTrackIdsByMid.end()) {
          continue;
        }
        auto stats = std::make_unique<webrtc::RTCInboundRtpStreamStats>(*inbound);
        stats->track_identifier = trackId->second;
        if (!completed) {
          completed = report->Copy();
        }
        completed->Take(stats->id());
        completed->AddStats(std::move(stats));
      }
      webrtc::scoped_refptr<const webrtc::RTCStatsReport> delivered = report;
      if (completed) {
        delivered = completed;
      }
      _completion.SucceedWith([delivered]() { return DecodeUtf8(StatsToJson(*delivered)); });
    }

  private:
    Completion _completion;
    std::map<std::string, std::string> _remoteTrackIdsByMid;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_STATS_COLLECTOR_CALLBACK_H_
