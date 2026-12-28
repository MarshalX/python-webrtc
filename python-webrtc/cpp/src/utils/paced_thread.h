//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_PACED_THREAD_H_
#define PYTHON_WEBRTC_UTILS_PACED_THREAD_H_

#include <chrono>
#include <condition_variable>
#include <functional>
#include <mutex>
#include <thread>
#include <utility>

#include <rtc_base/thread_annotations.h>

#include "libwebrtc_thread.h"

namespace python_webrtc {

  class PacedThread {
  public:
    ~PacedThread() {
      {
        const std::scoped_lock lock(_mutex);
        _stopping = true;
      }
      _stop.notify_all();
      if (_thread.joinable()) {
        _thread.join();
      }
    }

    PacedThread() = default;

    PacedThread(const PacedThread &) = delete;
    PacedThread &operator=(const PacedThread &) = delete;

    void Start(std::chrono::microseconds interval, std::function<void()> tick) {
      _thread = std::thread([this, interval, tick = std::move(tick)]() {
        TagNativeThread();
        auto nextTick = std::chrono::steady_clock::now();
        while (true) {
          {
            std::unique_lock<std::mutex> lock(_mutex);
            if (_stop.wait_until(lock, nextTick, [this]() RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex) { return _stopping; })) {
              return;
            }
          }
          const auto now = std::chrono::steady_clock::now();
          if (now - nextTick > kLongestLagCaughtUp) {
            nextTick = now;
          }
          nextTick += interval;
          tick();
        }
      });
    }

  private:
    static constexpr std::chrono::milliseconds kLongestLagCaughtUp{200};

    std::mutex _mutex;
    std::condition_variable _stop;
    bool _stopping RTC_GUARDED_BY(_mutex) = false;
    std::thread _thread;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_PACED_THREAD_H_
