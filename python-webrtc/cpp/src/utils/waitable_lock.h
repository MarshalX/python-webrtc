//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_WAITABLE_LOCK_H_
#define PYTHON_WEBRTC_UTILS_WAITABLE_LOCK_H_

#include <mutex>

#include <rtc_base/thread_annotations.h>

namespace python_webrtc {

  class RTC_SCOPED_LOCKABLE WaitableLock {
  public:
    explicit WaitableLock(std::mutex &mutex) RTC_EXCLUSIVE_LOCK_FUNCTION(mutex) : _lock(mutex) {}

    ~WaitableLock() RTC_UNLOCK_FUNCTION() = default;

    WaitableLock(const WaitableLock &) = delete;
    WaitableLock &operator=(const WaitableLock &) = delete;

    void Unlock() RTC_UNLOCK_FUNCTION() { _lock.unlock(); }

    std::unique_lock<std::mutex> &ToWaitWith() { return _lock; }

  private:
    std::unique_lock<std::mutex> _lock;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_WAITABLE_LOCK_H_
