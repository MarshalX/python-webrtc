//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_REMOTE_END_OF_CANDIDATES_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_REMOTE_END_OF_CANDIDATES_H_

#include <mutex>
#include <set>
#include <string>

#include <api/jsep.h>
#include <rtc_base/thread_annotations.h>

namespace python_webrtc {

  // libwebrtc: it doesn't take the end of candidates, so the remote description shows it
  class RemoteEndOfCandidates {
  public:
    using Mids = std::set<std::string>;

    void Add(const webrtc::SessionDescriptionInterface *description, const Mids &mids) {
      const std::scoped_lock lock(_mutex);
      if (_description != description) {
        _mids.clear();
        _description = description;
      }
      _mids.insert(mids.begin(), mids.end());
    }

    [[nodiscard]] Mids MidsOf(const webrtc::SessionDescriptionInterface *description) const {
      const std::scoped_lock lock(_mutex);
      return _description == description ? _mids : Mids();
    }

    void Forget() {
      const std::scoped_lock lock(_mutex);
      _mids.clear();
      _description = nullptr;
    }

  private:
    mutable std::mutex _mutex;
    Mids _mids RTC_GUARDED_BY(_mutex);
    const webrtc::SessionDescriptionInterface *_description RTC_GUARDED_BY(_mutex) = nullptr;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_REMOTE_END_OF_CANDIDATES_H_
