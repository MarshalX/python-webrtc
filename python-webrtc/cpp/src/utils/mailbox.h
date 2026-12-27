//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_MAILBOX_H_
#define PYTHON_WEBRTC_UTILS_MAILBOX_H_

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <utility>

#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "libwebrtc_thread.h"

namespace python_webrtc {

  struct Record {
    std::shared_ptr<void> source;
    uint64_t target = 0;
    const char *name = nullptr;
    uint64_t token = 0;
    bool failed = false;
    std::function<pybind11::tuple()> args;

    [[nodiscard]] bool IsEvent() const { return name != nullptr; }
  };

  class Mailbox : public std::enable_shared_from_this<Mailbox> {
  public:
    Mailbox();
    ~Mailbox();

    Mailbox(const Mailbox &) = delete;
    Mailbox &operator=(const Mailbox &) = delete;

    [[nodiscard]] uint64_t Id() const { return _id; }

    struct WakeEnds {
      int read;
      int write;
    };

    std::optional<int> EnableWake();

    bool AckWake();

    void DisableWake();

    void Post(Record record);

    void PostMarker(uint64_t key);

    pybind11::object Take();

    void Close();

    [[nodiscard]] bool Closed() const;

    [[nodiscard]] uint64_t Dropped() const;

    [[nodiscard]] size_t Size() const;

    static void Init(pybind11::module &m);

  private:
    std::optional<Record> TakeRecord();
    [[nodiscard]] const WakeEnds *WakeLocked() const RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);
    void CloseWakeLocked() RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);

    const uint64_t _id;
    mutable std::mutex _mutex;
    std::deque<Record> _records RTC_GUARDED_BY(_mutex);
    bool _loopIsDraining RTC_GUARDED_BY(_mutex) = false;
    bool _closed RTC_GUARDED_BY(_mutex) = false;
    uint64_t _dropped RTC_GUARDED_BY(_mutex) = 0;
    std::optional<WakeEnds> _wake RTC_GUARDED_BY(_mutex);
    int _wakeForks RTC_GUARDED_BY(_mutex) = 0;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_MAILBOX_H_
