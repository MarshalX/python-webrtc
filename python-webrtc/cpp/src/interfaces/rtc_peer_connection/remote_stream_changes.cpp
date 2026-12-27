//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "remote_stream_changes.h"

#include <utility>

#include <pc/rtp_media_utils.h>
#include <pc/session_description.h>

namespace python_webrtc {

  namespace {

    std::vector<std::string> remoteStreamIds(const webrtc::RtpTransceiverInterface &transceiver) {
      std::vector<std::string> ids;
      for (const auto &stream : transceiver.receiver()->streams()) {
        ids.push_back(stream->id());
      }
      return ids;
    }

    bool receivesFrom(const webrtc::SessionDescriptionInterface &remote,
                      const webrtc::RtpTransceiverInterface &transceiver) {
      const auto mid = transceiver.mid();
      const auto *content = mid ? remote.description()->GetContentByName(*mid) : nullptr;
      return content != nullptr && !content->rejected &&
             webrtc::RtpTransceiverDirectionHasSend(content->media_description()->direction());
    }

  } // namespace

  void RemoteStreamChanges::StartOperation(const Transceivers &transceivers) {
    _before.clear();
    for (const auto &transceiver : transceivers) {
      _before[transceiver.get()] = remoteStreamIds(*transceiver);
    }
    _fired.clear();
  }

  RemoteStreamChanges::Transceivers
  RemoteStreamChanges::FinishOperation(const Transceivers &transceivers,
                                       const webrtc::SessionDescriptionInterface &remote) {
    const auto before = std::exchange(_before, {});
    const auto fired = std::exchange(_fired, {});
    Transceivers moved;
    for (const auto &transceiver : transceivers) {
      const auto previous = before.find(transceiver.get());
      const bool known = previous != before.end();
      if (known && !fired.contains(transceiver.get()) && receivesFrom(remote, *transceiver) &&
          remoteStreamIds(*transceiver) != previous->second) {
        moved.push_back(transceiver);
      }
    }
    return moved;
  }

} // namespace python_webrtc
