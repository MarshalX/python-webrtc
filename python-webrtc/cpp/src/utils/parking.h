//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_PARKING_H_
#define PYTHON_WEBRTC_UTILS_PARKING_H_

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <map>
#include <mutex>
#include <string>

#include <rtc_base/thread_annotations.h>

#include "waitable_lock.h"

namespace python_webrtc {

  class Parking {
  public:
    static void StopHereIfHeld(const char *name) {
      if (HeldPoints().load(std::memory_order_acquire) == 0) {
        return;
      }
      auto &state = State();
      WaitableLock lock(state.mutex);
      auto it = state.points.find(name);
      if (it == state.points.end() || !it->second.held) {
        return;
      }
      auto &point = it->second;
      point.parked++;
      state.changed.notify_all();
      state.changed.wait(lock.ToWaitWith(), [&point]() { return !point.held; });
      point.parked--;
    }

    static bool IsHeld(const char *name) {
      if (HeldPoints().load(std::memory_order_acquire) == 0) {
        return false;
      }
      auto &state = State();
      const std::scoped_lock lock(state.mutex);
      auto it = state.points.find(name);
      return it != state.points.end() && it->second.held;
    }

    static void Hold(const std::string &name) {
      auto &state = State();
      const std::scoped_lock lock(state.mutex);
      auto &point = state.points[name];
      if (!point.held) {
        point.held = true;
        HeldPoints()++;
      }
    }

    static void Release(const std::string &name) {
      auto &state = State();
      {
        const std::scoped_lock lock(state.mutex);
        auto &point = state.points[name];
        if (!point.held) {
          return;
        }
        point.held = false;
        HeldPoints()--;
      }
      state.changed.notify_all();
    }

    static bool Parked(const std::string &name, double timeout) {
      auto &state = State();
      WaitableLock lock(state.mutex);
      auto &point = state.points[name];
      return state.changed.wait_for(lock.ToWaitWith(), std::chrono::duration<double>(timeout),
                                    [&point]() { return point.parked > 0; });
    }

  private:
    struct Point {
      bool held = false;
      int parked = 0;
    };

    struct Points {
      std::mutex mutex;
      std::condition_variable changed;
      std::map<std::string, Point> points RTC_GUARDED_BY(mutex);
    };

    static std::atomic<int> &HeldPoints() {
      static std::atomic<int> held{0};
      return held;
    }

    static Points &State() {
      static auto *state = new Points();
      return *state;
    }
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_PARKING_H_
