//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "draining_socket.h"

#include <algorithm>
#include <array>
#include <cstdint>
#include <limits>
#include <memory>
#include <optional>
#include <utility>
#include <vector>

#ifndef _WIN32
#include <cerrno>

#include <sys/ioctl.h>
#include <sys/socket.h>
#endif

#ifdef __linux__
#include <linux/sock_diag.h>
#endif

#include <rtc_base/physical_socket_server.h>

#include "network_socket_server.h"
#include "parking.h"

namespace python_webrtc {

  namespace {

#ifndef _WIN32
    void ShareAddress(int descriptor, bool share) {
      const int value = share ? 1 : 0;
      (void)setsockopt(descriptor, SOL_SOCKET, SO_REUSEADDR, &value, sizeof value);
      (void)setsockopt(descriptor, SOL_SOCKET, SO_REUSEPORT, &value, sizeof value);
    }
#endif

#ifdef __linux__
    // os: FIONREAD tells only the next datagram's size, so this is what is queued with the kernel's overhead
    int QueuedBytes(int descriptor) {
      std::array<uint32_t, SK_MEMINFO_VARS> memory{};
      socklen_t size = sizeof memory;
      if (getsockopt(descriptor, SOL_SOCKET, SO_MEMINFO, memory.data(), &size) != 0) {
        constexpr int kReadUntilEmpty = std::numeric_limits<int>::max();
        return kReadUntilEmpty;
      }
      return static_cast<int>(memory[SK_MEMINFO_RMEM_ALLOC]);
    }
#elif !defined(_WIN32)
    int QueuedBytes(int descriptor) {
      int queued = 0;
      // NOLINTNEXTLINE(cppcoreguidelines-pro-type-vararg): FIONREAD is only an ioctl
      return ioctl(descriptor, FIONREAD, &queued) == 0 ? queued : 0;
    }
#endif

#ifdef __clang_analyzer__
    constexpr bool kAnalyzerTakesSubscriptionsForLeaks = true;
#else
    constexpr bool kAnalyzerTakesSubscriptionsForLeaks = false;
#endif

    class DrainingSocket : public webrtc::Socket {
    public:
      DrainingSocket(NetworkSocketServer &server, webrtc::Socket *socket, webrtc::Buffer &sharedBuffer,
                     int receiveBuffer)
          : _server(server), _socket(socket), _sharedBuffer(sharedBuffer), _receiveBuffer(receiveBuffer) {
        if constexpr (!kAnalyzerTakesSubscriptionsForLeaks) {
          _socket->SubscribeReadEvent(this, [this](webrtc::Socket *) { Drain(); });
          _socket->SubscribeWriteEvent(this, [this](webrtc::Socket *) { NotifyWriteEvent(this); });
          _socket->SubscribeConnectEvent(this, [this](webrtc::Socket *) { NotifyConnectEvent(this); });
          _socket->SubscribeCloseEvent(this, [this](webrtc::Socket *, int error) { NotifyCloseEvent(this, error); });
        }
      }

      ~DrainingSocket() override {
        *_alive = false;
        DropSibling();
      }
      DrainingSocket(const DrainingSocket &) = delete;
      DrainingSocket &operator=(const DrainingSocket &) = delete;
      DrainingSocket(DrainingSocket &&) = delete;
      DrainingSocket &operator=(DrainingSocket &&) = delete;

      // libwebrtc: its UDP socket reads this for every packet it sends, so the kernel is asked once, on bind
      [[nodiscard]] webrtc::SocketAddress GetLocalAddress() const override {
        return _local ? *_local : _socket->GetLocalAddress();
      }
      [[nodiscard]] webrtc::SocketAddress GetRemoteAddress() const override { return _socket->GetRemoteAddress(); }
      int Bind(const webrtc::SocketAddress &address) override {
        _local.reset();
        const int result = _socket->Bind(address);
        if (result == 0) {
          if (auto local = _socket->GetLocalAddress(); !local.IsNil()) {
            _local = std::move(local);
          }
        }
        return result;
      }
      int Connect(const webrtc::SocketAddress &address) override {
        _local.reset();
        return _socket->Connect(address);
      }
      int Send(const void *data, size_t size) override { return _socket->Send(data, size); }
      int SendTo(const void *data, size_t size, const webrtc::SocketAddress &address) override {
        if (_sibling && address == _siblingRemote) {
          return SendOnSibling(data, size, address);
        }
        CountSend(address);
        if (SiblingDue(address)) {
          if (const auto sent = SendOnNewSibling(data, size, address)) {
            return *sent;
          }
        }
        return _socket->SendTo(data, size, address);
      }
      int Recv(void *data, size_t size, int64_t *timestamp) override {
        return Read(Reading()->Recv(data, size, timestamp));
      }
      int RecvFrom(void *data, size_t size, webrtc::SocketAddress *address, int64_t *timestamp) override {
        return Read(Reading()->RecvFrom(data, size, address, timestamp));
      }
      int RecvFrom(ReceiveBuffer &buffer) override {
        ReceiveBuffer shared(_sharedBuffer);
        webrtc::Socket *reading = Reading();
        int received = Read(reading->RecvFrom(shared));
        if (received >= 0 && reading == _socket.get()) {
          constexpr int kCountedForAnEmptyDatagram = 1;
          _backlogBeforeSibling -= std::max(received, kCountedForAnEmptyDatagram);
          if (shared.source_address == _lastSource) {
            _receives = std::min(_receives + 1, kSiblingSends);
          } else {
            _lastSource = shared.source_address;
            _receives = 1;
          }
        }
        // libwebrtc: its UDP socket reads its local address to log a failed read, but not an empty one
        if (received < 0 && (webrtc::IsBlockingError(reading->GetError()) || reading != _socket.get())) {
          received = 0;
        }
        buffer.payload.SetData(_sharedBuffer.data(), received > 0 ? static_cast<size_t>(received) : 0);
        buffer.source_address = shared.source_address;
        buffer.arrival_time = shared.arrival_time;
        buffer.ecn = shared.ecn;
        return received;
      }
      int Listen(int backlog) override { return _socket->Listen(backlog); }
      webrtc::Socket *Accept(webrtc::SocketAddress *address) override { return _socket->Accept(address); }
      int Close() override {
        _local.reset();
        DropSibling();
        return _socket->Close();
      }
      [[nodiscard]] int GetError() const override { return _socket->GetError(); }
      void SetError(int error) override { _socket->SetError(error); }
      [[nodiscard]] ConnState GetState() const override { return _socket->GetState(); }
      int GetOption(Option option, int *value) override { return _socket->GetOption(option, value); }
      int SetOption(Option option, int value) override {
        std::erase_if(_optionsForSibling, [&](const auto &set) { return set.first == option; });
        _optionsForSibling.emplace_back(option, value);
        if (_sibling) {
          (void)SetOptionOn(*_sibling, option, value);
        }
        return SetOptionOn(*_socket, option, value);
      }

    private:
      static constexpr int kMaxReadsPerEvent = 64;
      static constexpr int kSiblingSends = 32;

      int SetOptionOn(webrtc::Socket &socket, Option option, int value) const {
        if (option == OPT_RCVBUF && value < _receiveBuffer && socket.SetOption(option, _receiveBuffer) == 0) {
          return 0;
        }
        return socket.SetOption(option, value);
      }

      [[nodiscard]] webrtc::Socket *Reading() const { return _reading != nullptr ? _reading : _socket.get(); }

      void CountSend(const webrtc::SocketAddress &address) {
        if (address == _lastDestination) {
          _sends = std::min(_sends + 1, kSiblingSends);
        } else {
          _lastDestination = address;
          _sends = 1;
        }
      }

      [[nodiscard]] bool SiblingDue(const webrtc::SocketAddress &address) const {
        const bool steadyBothWays = _sends == kSiblingSends && _receives == kSiblingSends &&
                                    _lastDestination == address && _lastSource == address;
        return steadyBothWays && !_sibling && !_siblingsGivenUp && _server.SiblingsAllowed();
      }

      std::optional<int> SendOnNewSibling(const void *data, size_t size, const webrtc::SocketAddress &remote) {
#ifndef _WIN32
        auto sibling = ConnectSiblingSharingAddress(remote);
        if (!sibling) {
          _siblingsGivenUp = true;
          return std::nullopt;
        }
        const int descriptor = Descriptor(*_socket);
        const int siblingDescriptor = Descriptor(*sibling);
        const bool standInForFirewall = Parking::IsHeld("sibling.shutdown");
        if (standInForFirewall) {
          (void)shutdown(siblingDescriptor, SHUT_WR);
        }
        _sibling = std::move(sibling);
        _siblingRemote = remote;
        NetworkSocketServer::CountSibling();
        // os: the first thing once connected, as macOS's firewall shuts down a socket that receives before it sends
        const int sent = SendOnSibling(data, size, remote);
        ShareAddress(descriptor, false);
        if (!_sibling) {
          return sent;
        }
        ShareAddress(siblingDescriptor, false);
        SubscribeToSibling();
        _backlogBeforeSibling = QueuedBytes(descriptor);
        return sent;
#else
        (void)data;
        (void)size;
        (void)remote;
        return std::nullopt;
#endif
      }

#ifndef _WIN32
      // os: the address is shared only until the first send, so no other socket can join it later
      std::unique_ptr<webrtc::Socket> ConnectSiblingSharingAddress(const webrtc::SocketAddress &remote) {
        if (!_local) {
          return nullptr;
        }
        std::unique_ptr<webrtc::Socket> sibling(_server.CreateUnwrappedSocket(_local->family(), SOCK_DGRAM));
        if (!sibling) {
          return nullptr;
        }
        if (_receiveBuffer > 0) {
          (void)sibling->SetOption(OPT_RCVBUF, _receiveBuffer);
        }
        for (const auto &[option, value] : _optionsForSibling) {
          (void)SetOptionOn(*sibling, option, value);
        }
        ShareAddress(Descriptor(*_socket), true);
        ShareAddress(Descriptor(*sibling), true);
        if (sibling->Bind(*_local) != 0 || sibling->Connect(remote) != 0) {
          ShareAddress(Descriptor(*_socket), false);
          return nullptr;
        }
        return sibling;
      }

      void SubscribeToSibling() {
        if constexpr (!kAnalyzerTakesSubscriptionsForLeaks) {
          _sibling->SubscribeReadEvent(this, [this](webrtc::Socket *) { DrainSibling(); });
          _sibling->SubscribeWriteEvent(this, [this](webrtc::Socket *) { NotifyWriteEvent(this); });
#ifdef __linux__
          _sibling->SubscribeCloseEvent(this, [this](webrtc::Socket *, int) { OnSiblingError(); });
#endif
        }
      }
#endif

      int SendOnSibling(const void *data, size_t size, const webrtc::SocketAddress &address) {
        const int sent = _sibling->Send(data, size);
        if (sent >= 0) {
          return sent;
        }
        const int error = _sibling->GetError();
#ifndef _WIN32
        // os: only a connected socket learns of the destination's ICMP port unreachable, and libwebrtc knows of none
        if (error == ECONNREFUSED) {
          return static_cast<int>(size);
        }
        if (error == EPIPE) {
          AbandonSibling();
          return _socket->SendTo(data, size, address);
        }
#endif
        _socket->SetError(error);
        return sent;
      }

      std::unique_ptr<webrtc::Socket> DetachSibling() {
        if (_reading == _sibling.get()) {
          _reading = nullptr;
        }
        _sibling->UnsubscribeReadEvent(this);
        _sibling->UnsubscribeWriteEvent(this);
        _sibling->UnsubscribeCloseEvent(this);
        _siblingRemote.Clear();
        return std::move(_sibling);
      }

      // os: a datagram can still arrive between connect and the first send, and macOS's firewall then shuts it down
      void AbandonSibling() {
        // libwebrtc: a socket can't be destroyed in its own read event, where this may run
        _abandonedSibling = DetachSibling();
        (void)_abandonedSibling->Close();
        _backlogBeforeSibling = 0;
        _siblingsGivenUp = true;
        NetworkSocketServer::CountAbandonedSibling();
      }

      void DropSibling() {
        if (_sibling) {
          (void)DetachSibling();
        }
      }

      // libwebrtc: after an ICMP error, which Linux reports to a connected socket, it's watched again only once read
      void OnSiblingError() {
        const auto alive = _alive;
        DrainSibling();
        if (*alive) {
          NotifyWriteEvent(this);
        }
      }

      void DrainSibling() {
        const auto alive = _alive;
        while (_backlogBeforeSibling > 0) {
          const Drained drained = Drain();
          if (!*alive || !_sibling) {
            return;
          }
          if (drained == Drained::kEmpty) {
            _backlogBeforeSibling = 0;
          }
        }
        _reading = _sibling.get();
        Drain();
        if (*alive) {
          _reading = nullptr;
        }
      }

#ifndef _WIN32
      static int Descriptor(webrtc::Socket &socket) {
        return static_cast<webrtc::SocketDispatcher &>(socket).GetDescriptor();
      }
#endif

      int Read(int result) {
        _read = result >= 0;
        return result;
      }

      enum class Drained : uint8_t { kEmpty, kMore, kDestroyed };

      Drained Drain() {
        const auto alive = _alive;
        for (int i = 0; i < kMaxReadsPerEvent; ++i) {
          _read = false;
          NotifyReadEvent(this);
          if (!*alive) {
            return Drained::kDestroyed;
          }
          if (!_read) {
            return Drained::kEmpty;
          }
        }
        return Drained::kMore;
      }

      NetworkSocketServer &_server;
      std::unique_ptr<webrtc::Socket> _socket;
      webrtc::Buffer &_sharedBuffer;
      const int _receiveBuffer;
      std::shared_ptr<bool> _alive = std::make_shared<bool>(true);
      bool _read = false;
      std::optional<webrtc::SocketAddress> _local;
      std::vector<std::pair<Option, int>> _optionsForSibling;
      std::unique_ptr<webrtc::Socket> _sibling;
      std::unique_ptr<webrtc::Socket> _abandonedSibling;
      bool _siblingsGivenUp = false;
      webrtc::SocketAddress _siblingRemote;
      webrtc::SocketAddress _lastDestination;
      int _sends = 0;
      webrtc::Socket *_reading = nullptr;
      int _backlogBeforeSibling = 0;
      webrtc::SocketAddress _lastSource;
      int _receives = 0;
    };

  } // namespace

  webrtc::Socket *CreateDrainingSocket(NetworkSocketServer &server, webrtc::Socket *socket,
                                       webrtc::Buffer &sharedBuffer, int receiveBuffer) {
    return new DrainingSocket(server, socket, sharedBuffer, receiveBuffer);
  }

} // namespace python_webrtc
