//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "port_allocator.h"

#include <utility>
#include <vector>

#include <p2p/client/basic_port_allocator.h>
#include <rtc_base/thread_annotations.h>

#include "libwebrtc_thread.h"

namespace python_webrtc {

  namespace {

    class DistinctNetworkChanges : public webrtc::NetworkManager {
    public:
      DistinctNetworkChanges(webrtc::NetworkManager &shared, webrtc::Thread *networkThread)
          : _shared(shared), _networkThread(networkThread) {}

      ~DistinctNetworkChanges() override {
        _shared.UnsubscribeNetworksChanged(this);
        _shared.UnsubscribeError(this);
      }

      DistinctNetworkChanges(const DistinctNetworkChanges &) = delete;
      DistinctNetworkChanges &operator=(const DistinctNetworkChanges &) = delete;

      void StartUpdating() override RTC_RUN_ON(_networkThread) {
        AssertRunsOn(_networkThread);
        // libwebrtc: a new session, like after an ICE restart, allocates its ports on the next notification
        _notified = false;
        if (_starts++ == 0) {
          _shared.SubscribeNetworksChanged(this, [this]() {
            AssertRunsOn(_networkThread);
            OnNetworksChanged();
          });
          _shared.SubscribeError(this, [this]() { NotifyError(); });
        }
        _shared.StartUpdating();
      }

      void StopUpdating() override RTC_RUN_ON(_networkThread) {
        AssertRunsOn(_networkThread);
        _shared.StopUpdating();
        if (--_starts == 0) {
          _shared.UnsubscribeNetworksChanged(this);
          _shared.UnsubscribeError(this);
        }
      }

      [[nodiscard]] std::vector<const webrtc::Network *> GetNetworks() const override { return _shared.GetNetworks(); }

      std::vector<const webrtc::Network *> GetAnyAddressNetworks() override { return _shared.GetAnyAddressNetworks(); }

      [[nodiscard]] EnumerationPermission enumeration_permission() const override {
        return _shared.enumeration_permission();
      }

      bool GetDefaultLocalAddress(int family, webrtc::IPAddress *address) const override {
        return _shared.GetDefaultLocalAddress(family, address);
      }

      [[nodiscard]] webrtc::MdnsResponderInterface *GetMdnsResponder() const override {
        return _shared.GetMdnsResponder();
      }

    private:
      using Snapshot = std::vector<std::pair<const webrtc::Network *, std::vector<webrtc::InterfaceAddress>>>;

      void OnNetworksChanged() RTC_RUN_ON(_networkThread) {
        Snapshot networks;
        for (const auto *network : _shared.GetNetworks()) {
          networks.emplace_back(network, network->GetIPs());
        }
        if (_notified && networks == _seen) {
          return;
        }
        _notified = true;
        _seen = std::move(networks);
        NotifyNetworksChanged();
      }

      webrtc::NetworkManager &_shared;
      webrtc::Thread *const _networkThread;
      int _starts RTC_GUARDED_BY(_networkThread) = 0;
      bool _notified RTC_GUARDED_BY(_networkThread) = false;
      Snapshot _seen RTC_GUARDED_BY(_networkThread);
    };

    struct OwnedBeforeAllocator {
      OwnedBeforeAllocator(std::shared_ptr<webrtc::NetworkManager> networks,
                           std::shared_ptr<webrtc::PacketSocketFactory> sockets, webrtc::Thread *networkThread)
          : networks(std::move(networks)), sockets(std::move(sockets)), view(*this->networks, networkThread) {}

      std::shared_ptr<webrtc::NetworkManager> networks;
      std::shared_ptr<webrtc::PacketSocketFactory> sockets;
      DistinctNetworkChanges view;
    };

    class ConnectionPortAllocator : private OwnedBeforeAllocator, public webrtc::BasicPortAllocator {
    public:
      ConnectionPortAllocator(const webrtc::Environment &env, std::shared_ptr<webrtc::NetworkManager> networks,
                              std::shared_ptr<webrtc::PacketSocketFactory> sockets, webrtc::Thread *networkThread,
                              bool tcpListen)
          : OwnedBeforeAllocator(std::move(networks), std::move(sockets), networkThread),
            BasicPortAllocator(env, &view, this->sockets.get()) {
        // libwebrtc: when both ends listen, every TCP port connects to every remote one, so few connections want it
        set_allow_tcp_listen(tcpListen);
      }

      webrtc::PortAllocatorSession *CreateSessionInternal(absl::string_view contentName, int component,
                                                          absl::string_view iceUfrag,
                                                          absl::string_view icePwd) override {
        // libwebrtc: the connection sets its 50 ms between gathering phases right before it starts its candidate pool
        constexpr uint32_t kNoDelay = 0;
        set_step_delay(kNoDelay);
        return BasicPortAllocator::CreateSessionInternal(contentName, component, iceUfrag, icePwd);
      }
    };

  } // namespace

  std::unique_ptr<webrtc::PortAllocator> CreatePortAllocator(const webrtc::Environment &env,
                                                             std::shared_ptr<webrtc::NetworkManager> networks,
                                                             std::shared_ptr<webrtc::PacketSocketFactory> sockets,
                                                             webrtc::Thread *networkThread, bool tcpListen) {
    return std::make_unique<ConnectionPortAllocator>(env, std::move(networks), std::move(sockets), networkThread,
                                                     tcpListen);
  }

} // namespace python_webrtc
