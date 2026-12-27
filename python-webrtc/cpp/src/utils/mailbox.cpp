//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "mailbox.h"

#include "../exceptions.h"
#include "dispatcher.h"
#include "fork.h"
#include "gil.h"
#include "libwebrtc_thread.h"
#include "parking.h"

#include <array>
#include <atomic>

#ifndef _WIN32
#include <cerrno>
#include <fcntl.h>
#include <unistd.h>
#endif

#ifdef __linux__
#include <sys/eventfd.h>
#endif

#include <pybind11/stl.h>

namespace python_webrtc {

  namespace {
    std::atomic<uint64_t> &NextMailboxId() {
      static std::atomic<uint64_t> next{1};
      return next;
    }

#ifdef _WIN32
    // cpython: no event loop on Windows can watch an fd
    std::optional<Mailbox::WakeEnds> OpenWake() {
      return std::nullopt;
    }

    void WriteWake(int /*channel*/) {}

    void ReadWakes(int /*channel*/) {}

    void CloseWake(const Mailbox::WakeEnds & /*ends*/) {}
#else
#ifdef __linux__
    // os: an eventfd adds up wakes in an 8-byte count
    using WakeUnit = uint64_t;

    std::optional<Mailbox::WakeEnds> OpenWake() {
      const int channel = ::eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
      if (channel < 0) {
        return std::nullopt;
      }
      return Mailbox::WakeEnds{.read = channel, .write = channel};
    }
#else
    using WakeUnit = char;

    // NOLINTBEGIN(cppcoreguidelines-pro-type-vararg): fcntl's flags
    void SetNonBlocking(int end) {
      (void)::fcntl(end, F_SETFL, ::fcntl(end, F_GETFL) | O_NONBLOCK);
      (void)::fcntl(end, F_SETFD, FD_CLOEXEC);
    }

    void SetNoSigPipe([[maybe_unused]] int end) {
#ifdef F_SETNOSIGPIPE
      (void)::fcntl(end, F_SETNOSIGPIPE, 1);
#endif
    }
    // NOLINTEND(cppcoreguidelines-pro-type-vararg)

    std::optional<Mailbox::WakeEnds> OpenWake() {
      std::array<int, 2> ends{};
      if (::pipe(ends.data()) != 0) {
        return std::nullopt;
      }
      for (const int end : ends) {
        SetNonBlocking(end);
      }
      SetNoSigPipe(ends[1]);
      return Mailbox::WakeEnds{.read = ends[0], .write = ends[1]};
    }
#endif

    // os: a full channel (EAGAIN) wakes the loop already
    void WriteWake(int channel) {
      const WakeUnit unit = 1;
      while (::write(channel, &unit, sizeof(unit)) < 0 && errno == EINTR) {
      }
    }

    void ReadWakes(int channel) {
      constexpr size_t kUnits = 64;
      std::array<WakeUnit, kUnits> units{};
      const auto full = static_cast<ssize_t>(sizeof(units));
      while (true) {
        // NOLINTNEXTLINE(clang-analyzer-unix.BlockInCriticalSection): non-blocking
        const ssize_t got = ::read(channel, units.data(), sizeof(units));
        const bool interrupted = got < 0 && errno == EINTR;
        if (got != full && !interrupted) {
          return;
        }
      }
    }

    void CloseWake(const Mailbox::WakeEnds &ends) {
      if (ends.write != ends.read) {
        (void)::close(ends.write);
      }
      (void)::close(ends.read);
    }
#endif
  } // namespace

  Mailbox::Mailbox() : _id(NextMailboxId()++) {}

  Mailbox::~Mailbox() {
    CloseWakeLocked();
  }

  void Mailbox::Post(Record record) {
    CheckNativeThreadDetached("Mailbox::Post");
    Parking::StopHereIfHeld("mailbox.post");
    const bool direct = !Parking::IsHeld("dispatcher.wake");

    bool wake = false;
    {
      const std::scoped_lock lock(_mutex);
      if (_closed) {
        // race: a dropped record is released on return, outside the lock
        _dropped++;
      } else {
        wake = !_loopIsDraining;
        _loopIsDraining = true;
        _records.push_back(std::move(record));
        const WakeEnds *ends = wake && direct ? WakeLocked() : nullptr;
        if (ends != nullptr) {
          WriteWake(ends->write);
          wake = false;
        }
      }
    }

    if (wake) {
      Dispatcher::Wake(_id);
    }
  }

  std::optional<int> Mailbox::EnableWake() {
    const std::scoped_lock lock(_mutex);
    if (_closed) {
      return std::nullopt;
    }
    if (!_wake) {
      _wake = OpenWake();
      _wakeForks = Forks().load();
    }
    const WakeEnds *ends = WakeLocked();
    return ends != nullptr ? std::optional(ends->read) : std::nullopt;
  }

  bool Mailbox::AckWake() {
    const std::scoped_lock lock(_mutex);
    const WakeEnds *ends = WakeLocked();
    if (ends == nullptr) {
      return false;
    }
    ReadWakes(ends->read);
    return true;
  }

  void Mailbox::DisableWake() {
    const std::scoped_lock lock(_mutex);
    CloseWakeLocked();
  }

  const Mailbox::WakeEnds *Mailbox::WakeLocked() const {
    return _wake.has_value() && _wakeForks == Forks().load() ? &*_wake : nullptr;
  }

  void Mailbox::CloseWakeLocked() {
    if (_wake) {
      CloseWake(*_wake);
      _wake.reset();
    }
  }

  void Mailbox::PostMarker(uint64_t key) {
    Post(Record{.token = key});
  }

  std::optional<Record> Mailbox::TakeRecord() {
    const std::scoped_lock lock(_mutex);
    if (_records.empty()) {
      _loopIsDraining = false;
      return std::nullopt;
    }
    std::optional<Record> record(std::move(_records.front()));
    _records.pop_front();
    return record;
  }

  pybind11::object Mailbox::Take() {
    while (auto taken = TakeRecord()) {
      Record &record = *taken;
      pybind11::object args = pybind11::none();
      if (record.args) {
        bool converted = false;
        CallUnraisable("Mailbox.take", [&]() {
          args = record.args();
          converted = true;
        });
        if (!converted && record.IsEvent()) {
          continue;
        }
        if (!converted) {
          record.failed = true;
          const RTCCallbackException error(webrtc::RTCErrorType::INTERNAL_ERROR,
                                           "The result of the operation couldn't be converted");
          args = pybind11::make_tuple(error.ToPython());
        }
      }
      const pybind11::object name =
          record.IsEvent() ? pybind11::object(pybind11::str(record.name)) : pybind11::object(pybind11::none());
      return pybind11::make_tuple(name, record.token, record.failed, args);
    }
    return pybind11::none();
  }

  void Mailbox::Close() {
    std::deque<Record> releasedAfterUnlock;
    {
      const std::scoped_lock lock(_mutex);
      _closed = true;
      releasedAfterUnlock.swap(_records);
      _dropped += releasedAfterUnlock.size();
      CloseWakeLocked();
    }
  }

  bool Mailbox::Closed() const {
    const std::scoped_lock lock(_mutex);
    return _closed;
  }

  uint64_t Mailbox::Dropped() const {
    const std::scoped_lock lock(_mutex);
    return _dropped;
  }

  size_t Mailbox::Size() const {
    const std::scoped_lock lock(_mutex);
    return _records.size();
  }

  void Mailbox::Init(pybind11::module &m) {
    pybind11::class_<Mailbox, std::shared_ptr<Mailbox>>(m, "Mailbox")
        .def(pybind11::init<>())
        .def_property_readonly("id", &Mailbox::Id)
        .def("take", &Mailbox::Take)
        .def("enableWake", &Mailbox::EnableWake)
        .def("ackWake", &Mailbox::AckWake)
        .def("disableWake", &Mailbox::DisableWake)
        .def("close", &Mailbox::Close, nogil())
        .def_property_readonly("closed", &Mailbox::Closed)
        .def_property_readonly("dropped", &Mailbox::Dropped)
        .def("postMarker", &Mailbox::PostMarker, nogil(), pybind11::arg("key"))
        .def("__len__", &Mailbox::Size);
  }

} // namespace python_webrtc
