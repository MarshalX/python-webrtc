//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_STATS_JSON_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_STATS_JSON_H_

#include <string>

#include <api/stats/rtc_stats_report.h>

namespace python_webrtc {

  // A report as JSON. libwebrtc's own ToJson() doesn't escape strings, like a label the remote peer chose.
  std::string StatsToJson(const webrtc::RTCStatsReport &report);

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_STATS_JSON_H_
