//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_WAKING_QUEUE_H_
#define PYTHON_WEBRTC_UTILS_WAKING_QUEUE_H_

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <mutex>
#include <optional>
#include <utility>

#include <rtc_base/thread_annotations.h>

namespace python_webrtc {

  template <typename Item>
  class WakingQueue {
  public:
    explicit WakingQueue(size_t limit) : _limit(limit) {}
    ~WakingQueue() = default;

    WakingQueue(const WakingQueue &) = delete;
    WakingQueue &operator=(const WakingQueue &) = delete;

    using WakePython = bool;

    [[nodiscard]] WakePython Push(Item item) {
      std::optional<Item> dropped;
      const std::scoped_lock lock(_mutex);
      if (_ended) {
        return false;
      }
      if (_items.size() >= _limit) {
        dropped = std::move(_items.front());
        _items.pop_front();
        ++_droppedCount;
      }
      _items.push_back(std::move(item));
      ++_pushedCount;
      return !std::exchange(_wakePending, true);
    }

    struct Popped {
      Popped(Item &&item, uint64_t droppedCount) : item(std::move(item)), droppedCount(droppedCount) {}

      Item item;
      uint64_t droppedCount;
    };

    std::optional<Popped> Pop() {
      std::optional<Popped> popped;
      const std::scoped_lock lock(_mutex);
      if (!_items.empty()) {
        popped.emplace(std::move(_items.front()), _droppedCount);
        _items.pop_front();
      }
      return popped;
    }

    // race: a pending wakeup may have been dropped before the loop was bound, so the end wakes Python once more
    WakePython End() {
      std::deque<Item> dropped;
      const std::scoped_lock lock(_mutex);
      std::swap(dropped, _items);
      return !std::exchange(_ended, true);
    }

    void AcknowledgeWake() {
      const std::scoped_lock lock(_mutex);
      _wakePending = false;
    }

    [[nodiscard]] bool Ended() const {
      const std::scoped_lock lock(_mutex);
      return _ended;
    }

    [[nodiscard]] uint64_t PushedCount() const { return _pushedCount; }

    [[nodiscard]] uint64_t DroppedCount() const { return _droppedCount; }

  private:
    const size_t _limit;
    mutable std::mutex _mutex;
    std::deque<Item> _items RTC_GUARDED_BY(_mutex);
    bool _ended RTC_GUARDED_BY(_mutex) = false;
    bool _wakePending RTC_GUARDED_BY(_mutex) = false;
    std::atomic<uint64_t> _pushedCount = 0;
    std::atomic<uint64_t> _droppedCount = 0;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_WAKING_QUEUE_H_
