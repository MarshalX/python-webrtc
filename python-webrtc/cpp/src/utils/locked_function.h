//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_LOCKED_FUNCTION_H_
#define PYTHON_WEBRTC_UTILS_LOCKED_FUNCTION_H_

#include <functional>
#include <mutex>
#include <utility>

#include <rtc_base/thread_annotations.h>

namespace python_webrtc {

  template <typename Signature>
  class LockedFunction {
  public:
    void Set(std::function<Signature> function) {
      const std::scoped_lock lock(_mutex);
      _function = std::move(function);
    }

    // race: called out of the lock, as a call waits for libwebrtc threads, which may be setting it
    std::function<Signature> Get() {
      const std::scoped_lock lock(_mutex);
      return _function;
    }

  private:
    std::mutex _mutex;
    std::function<Signature> _function RTC_GUARDED_BY(_mutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_LOCKED_FUNCTION_H_
