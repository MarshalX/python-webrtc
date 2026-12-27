//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_DISPATCHER_H_
#define PYTHON_WEBRTC_UTILS_DISPATCHER_H_

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <optional>
#include <set>

#include <pybind11/pybind11.h>

#include <rtc_base/thread_annotations.h>

namespace python_webrtc {

  class Dispatcher {
  public:
    static void Destroy(std::function<void()> destroy, int generation);

    static void Wake(uint64_t mailbox);

    static void SetWake(pybind11::function wake);

    static void StopAtExit();

#if PY_VERSION_HEX < 0x030E0000
    class PythonEntry {
    public:
      PythonEntry();
      ~PythonEntry();

      PythonEntry(const PythonEntry &) = delete;
      PythonEntry &operator=(const PythonEntry &) = delete;

      explicit operator bool() const { return _entered; }

    private:
      bool _entered = false;
    };
#endif

    static bool IsCurrent();

    // race: held across a fork, or the child may get the queue locked by a thread it doesn't have
    static void LockForFork() RTC_EXCLUSIVE_LOCK_FUNCTION(QueueMutex());
    static void UnlockAfterFork() RTC_UNLOCK_FUNCTION(QueueMutex());
    static void UnlockInForkedChild() RTC_UNLOCK_FUNCTION(QueueMutex());
    static std::mutex &QueueMutex() RTC_LOCK_RETURNED(Instance()._mutex) { return Instance()._mutex; }

    static int Threads();

    static void Idle();

    static void Init(pybind11::module &m);

  private:
    Dispatcher();

    static Dispatcher &Instance();

    class RTC_SCOPED_LOCKABLE ForkAwareLock {
    public:
      explicit ForkAwareLock(Dispatcher &dispatcher) RTC_EXCLUSIVE_LOCK_FUNCTION(dispatcher._mutex);
      ~ForkAwareLock() RTC_UNLOCK_FUNCTION() = default;

      ForkAwareLock(const ForkAwareLock &) = delete;
      ForkAwareLock &operator=(const ForkAwareLock &) = delete;

      std::unique_lock<std::mutex> &ToWaitWith() { return _lock; }

    private:
      std::unique_lock<std::mutex> _lock;
    };

    void StartOverIfForked() RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);
    void StartLocked() RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);
    [[noreturn]] void Run();
    void WakeLoops(const std::set<uint64_t> &mailboxes);
    void EnterPython(const std::function<void()> &function);

    std::mutex _mutex;
    std::condition_variable _posted;
    std::condition_variable _idle;
    std::condition_variable _left;
    std::deque<std::function<void()>> _destroys RTC_GUARDED_BY(_mutex);
    std::set<uint64_t> _wakes RTC_GUARDED_BY(_mutex);
    int _generation RTC_GUARDED_BY(_mutex);
    bool _started RTC_GUARDED_BY(_mutex) = false;
    bool _running RTC_GUARDED_BY(_mutex) = false;
    bool _entering RTC_GUARDED_BY(_mutex) = false;
    std::atomic<bool> _exiting{false};
    std::atomic<int> _threads{0};
    std::optional<pybind11::function> _wake RTC_GUARDED_BY(_mutex);
#if PY_VERSION_HEX >= 0x030F0000
    PyInterpreterView *_view = nullptr;
#endif
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_DISPATCHER_H_
