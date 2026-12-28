//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "stats_json.h"

#include <array>
#include <cstdio>
#include <string_view>
#include <vector>

#include <api/stats/attribute.h>
#include <api/stats/rtc_stats.h>

namespace python_webrtc {

  namespace {

    void AppendString(std::string &json, std::string_view text) {
      constexpr unsigned char firstPrintable = 0x20;
      json += '"';
      for (const char character : text) {
        const auto byte = static_cast<unsigned char>(character);
        if (character == '"' || character == '\\') {
          json += '\\';
          json += character;
        } else if (byte < firstPrintable) {
          std::array<char, sizeof("\\u0000")> escaped{};
          // NOLINTNEXTLINE(cppcoreguidelines-pro-type-vararg)
          (void)std::snprintf(escaped.data(), escaped.size(), "\\u%04x", static_cast<unsigned>(byte));
          json += escaped.data();
        } else {
          json += character;
        }
      }
      json += '"';
    }

    void AppendAttribute(std::string &json, const webrtc::Attribute &attribute) {
      if (attribute.holds_alternative<std::string>()) {
        AppendString(json, attribute.get<std::string>());
      } else if (attribute.holds_alternative<std::vector<std::string>>()) {
        json += '[';
        std::string_view separator;
        for (const auto &element : attribute.get<std::vector<std::string>>()) {
          json += separator;
          AppendString(json, element);
          separator = ",";
        }
        json += ']';
      } else {
        // libwebrtc: the rest are numbers, booleans, and maps of numbers by its own names
        json += attribute.ToString();
      }
    }

    void AppendStats(std::string &json, const webrtc::RTCStats &stats) {
      json += R"({"type":)";
      AppendString(json, stats.type());
      json += R"(,"id":)";
      AppendString(json, stats.id());
      json += R"(,"timestamp":)";
      json += std::to_string(stats.timestamp().us());
      for (const auto &attribute : stats.Attributes()) {
        if (attribute.has_value()) {
          json += ',';
          AppendString(json, attribute.name());
          json += ':';
          AppendAttribute(json, attribute);
        }
      }
      json += '}';
    }

  } // namespace

  std::string StatsToJson(const webrtc::RTCStatsReport &report) {
    std::string json = "[";
    for (const auto &stats : report) {
      if (json.size() > 1) {
        json += ',';
      }
      AppendStats(json, stats);
    }
    json += ']';
    return json;
  }

} // namespace python_webrtc
