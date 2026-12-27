//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_SURFACED_H_
#define PYTHON_WEBRTC_UTILS_SURFACED_H_

#include <mutex>
#include <optional>
#include <utility>

#include <rtc_base/thread_annotations.h>

namespace python_webrtc {

  template <typename T>
  class Surfaced {
  public:
    void KeepShowing(bool bound, const T &previous) {
      const std::scoped_lock lock(_mutex);
      if (!bound) {
        _shown.reset();
      } else if (!_shown) {
        _shown = previous;
      }
    }

    void ShowUntilFirstEvent(const T &value) { KeepShowing(true, value); }

    void Show(T value) {
      const std::scoped_lock lock(_mutex);
      _shown = std::move(value);
    }

    template <typename F>
    void Update(F update) {
      const std::scoped_lock lock(_mutex);
      if (_shown) {
        update(*_shown);
      }
    }

    void Clear() {
      const std::scoped_lock lock(_mutex);
      _shown.reset();
    }

    T ShownOr(const T &live) {
      const std::scoped_lock lock(_mutex);
      return _shown ? *_shown : live;
    }

    template <typename ReadLive>
    T Read(bool bound, ReadLive readLive) {
      if (!bound) {
        Clear();
        return readLive();
      }
      if (auto shown = Shown()) {
        return *shown;
      }
      const T live = readLive();
      return ShownOr(live);
    }

  private:
    std::optional<T> Shown() {
      const std::scoped_lock lock(_mutex);
      return _shown;
    }

    std::mutex _mutex;
    std::optional<T> _shown RTC_GUARDED_BY(_mutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_SURFACED_H_
