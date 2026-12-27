//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "network_socket_server.h"

#ifdef __APPLE__
#include <array>
#include <cerrno>
#include <cstdint>
#include <memory>
#include <mutex>
#include <utility>

#include <sys/event.h>
#include <unistd.h>

#include <rtc_base/checks.h>
#include <rtc_base/time_utils.h>
#endif

#ifndef _WIN32
#include <sys/socket.h>
#endif

#include "draining_socket.h"

namespace python_webrtc {

#ifdef __APPLE__
  namespace {

    // libwebrtc: it sets this on iOS only, and a send to a closed peer raises SIGPIPE, fatal by default
    void NoSigpipe(int descriptor) {
      const int value = 1;
      (void)setsockopt(descriptor, SOL_SOCKET, SO_NOSIGPIPE, &value, sizeof value);
    }

    // libwebrtc: it changes a socket's events through these virtual methods
    class KqueueDispatcher : public webrtc::SocketDispatcher {
    public:
      explicit KqueueDispatcher(NetworkSocketServer &server) : SocketDispatcher(&server), _server(server) {}
      KqueueDispatcher(SOCKET descriptor, NetworkSocketServer &server)
          : SocketDispatcher(descriptor, &server), _server(server) {}
      ~KqueueDispatcher() override { _server.Unwatch(this); }
      KqueueDispatcher(const KqueueDispatcher &) = delete;
      KqueueDispatcher &operator=(const KqueueDispatcher &) = delete;
      KqueueDispatcher(KqueueDispatcher &&) = delete;
      KqueueDispatcher &operator=(KqueueDispatcher &&) = delete;

      int Close() override {
        _server.Unwatch(this);
        return SocketDispatcher::Close();
      }

    protected:
      void SetEnabledEvents(uint8_t events) override {
        SocketDispatcher::SetEnabledEvents(events);
        _server.Watch(this);
      }
      void EnableEvents(uint8_t events) override {
        SocketDispatcher::EnableEvents(events);
        _server.Watch(this);
      }
      void DisableEvents(uint8_t events) override {
        SocketDispatcher::DisableEvents(events);
        _server.Watch(this);
      }

    private:
      NetworkSocketServer &_server;
    };

    // NOLINTNEXTLINE(readability-function-cognitive-complexity): in the order of libwebrtc's ProcessEvents
    void ProcessEvent(webrtc::SocketDispatcher *dispatcher, const struct kevent &event) {
      const bool readable = event.filter == EVFILT_READ;
      const bool writable = event.filter == EVFILT_WRITE;
      const bool ended = (event.flags & EV_EOF) != 0;
      int error = 0;
      if ((event.flags & EV_ERROR) != 0) {
        error = static_cast<int>(event.data);
      } else if (ended) {
        error = static_cast<int>(event.fflags);
      }
      const uint32_t requested = dispatcher->GetRequestedEvents();
      uint32_t events = 0;
      if (readable) {
        if (error != 0 || (ended && dispatcher->IsDescriptorClosed())) {
          events |= webrtc::DE_CLOSE;
        } else if ((requested & webrtc::DE_ACCEPT) != 0) {
          events |= webrtc::DE_ACCEPT;
        } else {
          events |= webrtc::DE_READ;
        }
      }
      if (writable) {
        if ((requested & webrtc::DE_CONNECT) != 0) {
          if (error == 0) {
            events |= webrtc::DE_CONNECT;
          }
        } else {
          events |= webrtc::DE_WRITE;
        }
      }
      if (error != 0) {
        events |= webrtc::DE_CLOSE;
      }
      if (events != 0) {
        dispatcher->OnEvent(events, error);
      }
    }

  } // namespace

  NetworkSocketServer::NetworkSocketServer(int receiveBuffer, bool siblings)
      : _receiveBuffer(receiveBuffer), _siblings(siblings), _kqueue(kqueue()) {
    RTC_CHECK(_kqueue >= 0) << "kqueue failed: " << errno;
    struct kevent wake{};
    EV_SET(&wake, 0, EVFILT_USER, EV_ADD | EV_CLEAR, 0, 0, nullptr);
    RTC_CHECK(kevent(_kqueue, &wake, 1, nullptr, 0, nullptr) == 0);
  }

  NetworkSocketServer::~NetworkSocketServer() {
    close(_kqueue);
  }

  webrtc::Socket *NetworkSocketServer::CreateSocket(int family, int type) {
    auto *dispatcher = new KqueueDispatcher(*this);
    if (!dispatcher->Create(family, type)) {
      delete dispatcher;
      return nullptr;
    }
    NoSigpipe(dispatcher->GetDescriptor());
    return Created(dispatcher, type);
  }

  webrtc::Socket *NetworkSocketServer::CreateUnwrappedSocket(int family, int type) {
    auto *dispatcher = new KqueueDispatcher(*this);
    if (!dispatcher->Create(family, type)) {
      delete dispatcher;
      return nullptr;
    }
    NoSigpipe(dispatcher->GetDescriptor());
    return dispatcher;
  }

  webrtc::Socket *NetworkSocketServer::WrapSocket(SOCKET descriptor) {
    auto *dispatcher = new KqueueDispatcher(descriptor, *this);
    if (!dispatcher->Initialize()) {
      delete dispatcher;
      return nullptr;
    }
    NoSigpipe(descriptor);
    // libwebrtc: its constructor sets the events, before KqueueDispatcher's methods apply
    Watch(dispatcher);
    return dispatcher;
  }

  // NOLINTNEXTLINE(readability-function-size): the statements are of the EV_SET macro
  void NetworkSocketServer::Watch(webrtc::SocketDispatcher *dispatcher) {
    const int descriptor = dispatcher->GetDescriptor();
    if (descriptor == INVALID_SOCKET) {
      return;
    }
    const uint32_t requested = dispatcher->GetRequestedEvents();
    const bool read = (requested & (webrtc::DE_READ | webrtc::DE_ACCEPT)) != 0;
    const bool write = (requested & (webrtc::DE_WRITE | webrtc::DE_CONNECT)) != 0;
    const std::scoped_lock lock(_mutex);
    auto &watched = _watched[dispatcher];
    if (!watched) {
      watched = std::make_unique<Watched>(Watched{.dispatcher = dispatcher});
    }
    std::array<struct kevent, 2> changes{};
    int count = 0;
    if (read != watched->read) {
      EV_SET(&changes[count++], descriptor, EVFILT_READ, read ? EV_ADD : EV_DELETE, 0, 0, watched.get());
      watched->read = read;
    }
    if (write != watched->write) {
      EV_SET(&changes[count++], descriptor, EVFILT_WRITE, write ? EV_ADD : EV_DELETE, 0, 0, watched.get());
      watched->write = write;
    }
    if (count > 0) {
      (void)kevent(_kqueue, changes.data(), count, nullptr, 0, nullptr);
    }
  }

  void NetworkSocketServer::Unwatch(webrtc::SocketDispatcher *dispatcher) {
    const std::scoped_lock lock(_mutex);
    auto it = _watched.find(dispatcher);
    if (it == _watched.end()) {
      return;
    }
    const int descriptor = dispatcher->GetDescriptor();
    std::array<struct kevent, 2> changes{};
    int count = 0;
    if (descriptor != INVALID_SOCKET && it->second->read) {
      EV_SET(&changes[count++], descriptor, EVFILT_READ, EV_DELETE, 0, 0, nullptr);
    }
    if (descriptor != INVALID_SOCKET && it->second->write) {
      EV_SET(&changes[count++], descriptor, EVFILT_WRITE, EV_DELETE, 0, 0, nullptr);
    }
    if (count > 0) {
      (void)kevent(_kqueue, changes.data(), count, nullptr, 0, nullptr);
    }
    it->second->dispatcher = nullptr;
    _unwatched.push_back(std::move(it->second));
    _watched.erase(it);
  }

  bool NetworkSocketServer::Wait(webrtc::TimeDelta max_wait_duration, bool process_io) {
    if (!process_io) {
      // libwebrtc: without I/O it only waits for its own signal, which WakeUp() sends too
      return PhysicalSocketServer::Wait(max_wait_duration, false);
    }
    {
      const std::scoped_lock lock(_mutex);
      _unwatched.clear();
    }
    timespec timeout{};
    const timespec *wait = nullptr;
    if (max_wait_duration.IsFinite()) {
      const int64_t micros = max_wait_duration.us();
      timeout.tv_sec = static_cast<time_t>(micros / webrtc::kNumMicrosecsPerSec);
      timeout.tv_nsec = static_cast<long>((micros % webrtc::kNumMicrosecsPerSec) * webrtc::kNumNanosecsPerMicrosec);
      wait = &timeout;
    }
    constexpr int kMaxEvents = 128;
    std::array<struct kevent, kMaxEvents> events{};
    const int count = kevent(_kqueue, nullptr, 0, events.data(), kMaxEvents, wait);
    if (count < 0) {
      return errno == EINTR;
    }
    for (int i = 0; i < count; ++i) {
      const auto &event = events[static_cast<size_t>(i)];
      if (event.filter == EVFILT_USER) {
        continue;
      }
      webrtc::SocketDispatcher *nullIfClosedByAnEarlierEvent = nullptr;
      {
        const std::scoped_lock lock(_mutex);
        nullIfClosedByAnEarlierEvent = static_cast<Watched *>(event.udata)->dispatcher;
      }
      if (nullIfClosedByAnEarlierEvent != nullptr) {
        ProcessEvent(nullIfClosedByAnEarlierEvent, event);
      }
    }
    return true;
  }

  void NetworkSocketServer::WakeUp() {
    struct kevent wake{};
    EV_SET(&wake, 0, EVFILT_USER, 0, NOTE_TRIGGER, 0, nullptr);
    (void)kevent(_kqueue, &wake, 1, nullptr, 0, nullptr);
    PhysicalSocketServer::WakeUp();
  }
#else
  NetworkSocketServer::NetworkSocketServer(int receiveBuffer, bool siblings)
      : _receiveBuffer(receiveBuffer), _siblings(siblings) {}

  NetworkSocketServer::~NetworkSocketServer() = default;

  webrtc::Socket *NetworkSocketServer::CreateSocket(int family, int type) {
    return Created(webrtc::PhysicalSocketServer::CreateSocket(family, type), type);
  }

  webrtc::Socket *NetworkSocketServer::CreateUnwrappedSocket(int family, int type) {
    return webrtc::PhysicalSocketServer::CreateSocket(family, type);
  }
#endif

  webrtc::Socket *NetworkSocketServer::Created(webrtc::Socket *socket, int type) {
    if (socket == nullptr || type != SOCK_DGRAM) {
      return socket;
    }
    if (_receiveBuffer > 0) {
      (void)socket->SetOption(webrtc::Socket::OPT_RCVBUF, _receiveBuffer);
    }
    return CreateDrainingSocket(*this, socket, _sharedBuffer, _receiveBuffer);
  }

} // namespace python_webrtc
