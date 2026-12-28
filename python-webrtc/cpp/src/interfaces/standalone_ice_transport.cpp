//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_ice_transport.h"

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <api/environment/environment_factory.h>
#include <p2p/base/p2p_constants.h>
#include <p2p/base/p2p_transport_channel.h>
#include <p2p/base/port_allocator.h>
#include <pc/ice_server_parsing.h>
#include <pc/ice_transport.h>
#include <rtc_base/crypto_random.h>

#include "../exceptions.h"
#include "../utils/libwebrtc_thread.h"
#include "../utils/port_allocator.h"

namespace python_webrtc {

  namespace {
    constexpr uint32_t kNoDelayBetweenPhases = 0;
    // libwebrtc: the setup it gives a connection's allocator
    std::unique_ptr<webrtc::PortAllocator> CreateStandalonePortAllocator(const webrtc::Environment &env,
                                                                         PeerConnectionFactory &factory) {
      auto allocator = CreatePortAllocator(env, factory.networkManager(), factory.packetSocketFactory(),
                                           factory.workerThread(), /*tcpListen=*/false);
      allocator->Initialize();
      uint32_t flags =
          allocator->flags() | webrtc::PORTALLOCATOR_ENABLE_SHARED_SOCKET | webrtc::PORTALLOCATOR_ENABLE_IPV6_ON_WIFI;
      if (!env.field_trials().IsDisabled("WebRTC-IPv6Default")) {
        flags |= webrtc::PORTALLOCATOR_ENABLE_IPV6;
      }
      allocator->set_flags(flags);
      allocator->set_step_delay(kNoDelayBetweenPhases);
      allocator->SetNetworkIgnoreMask(factory.networkIgnoreMask());
      return allocator;
    }
  } // namespace

  struct StandaloneIce {
    explicit StandaloneIce(PeerConnectionFactory &factory)
        : env(webrtc::CreateEnvironment(factory.fieldTrials().CreateCopy())),
          allocator(CreateStandalonePortAllocator(env, factory)) {}

    ~StandaloneIce() { Stop(); }

    void Stop() {
      if (transport) {
        transport->Clear();
      }
      channel = nullptr;
    }

    StandaloneIce(const StandaloneIce &) = delete;
    StandaloneIce &operator=(const StandaloneIce &) = delete;

    webrtc::Environment env;
    std::unique_ptr<webrtc::PortAllocator> allocator;
    std::unique_ptr<webrtc::P2PTransportChannel> channel;
    webrtc::scoped_refptr<webrtc::IceTransportWithPointer> transport;
  };

  std::shared_ptr<RTCIceTransport>
  RTCIceTransport::CreateStandalone(const std::shared_ptr<PeerConnectionFactory> &factory) {
    std::shared_ptr<StandaloneIce> standalone;
    webrtc::scoped_refptr<webrtc::IceTransportInterface> transport;
    const IceCredentials local{.usernameFragment = webrtc::CreateRandomString(webrtc::ICE_UFRAG_LENGTH),
                               .password = webrtc::CreateRandomString(webrtc::ICE_PWD_LENGTH)};
    BlockingCallOn(factory->workerThread(), [&]() {
      standalone = std::make_shared<StandaloneIce>(*factory);
      webrtc::IceTransportInit init(standalone->env);
      init.set_port_allocator(standalone->allocator.get());
      standalone->channel = webrtc::P2PTransportChannel::Create("", 1, std::move(init));
      standalone->transport = webrtc::make_ref_counted<webrtc::IceTransportWithPointer>(standalone->channel.get());
      transport = standalone->transport;
      transport->internal()->SetIceParameters(webrtc::IceParameters(local.usernameFragment, local.password, false));
    });

    auto wrapper = registry().GetOrCreate(factory, transport);
    {
      const std::scoped_lock lock(wrapper->_mutex);
      wrapper->_standalone = std::move(standalone);
      wrapper->_localParameters = local;
    }
    BlockingCallOn(factory->workerThread(), [&]() {
      auto *internal = transport->internal();
      auto *self = wrapper.get();
      internal->SubscribeCandidateGathered(
          self, self->Guard([self](webrtc::IceTransportInternal *, const webrtc::Candidate &candidate) {
            if (self->Stopped()) {
              return;
            }
            IceCandidateInit init(*webrtc::CreateIceCandidate("", 0, candidate));
            self->AddLocalCandidate(init);
            self->Emit("icecandidate", std::optional<IceCandidateInit>(init));
          }));
      // spec: when both ends take the same role, the one told to switch does (RFC 8445 section 7.3.1.1)
      internal->SubscribeRoleConflict(self, self->Guard([self](webrtc::IceTransportInternal *transport) {
        if (!self->Stopped()) {
          transport->SetIceRole(transport->GetIceRole() == webrtc::ICEROLE_CONTROLLING ? webrtc::ICEROLE_CONTROLLED
                                                                                       : webrtc::ICEROLE_CONTROLLING);
        }
      }));
      internal->SetCandidatePairChangeCallback(
          self->Guard([self](const webrtc::CandidatePairChangeEvent &) { self->EmitSelectedPairIfChanged(); }));
    });
    return wrapper;
  }

  void RTCIceTransport::Gather(webrtc::PeerConnectionInterface::IceTransportsType policy,
                               const std::vector<IceServerInit> &iceServers) {
    auto servers = toIceServers(iceServers);
    webrtc::RTCError error;
    BlockingCallOn(_factory->workerThread(), [&]() {
      webrtc::ServerAddresses stunServers;
      std::vector<webrtc::RelayServerConfig> turnServers;
      error = webrtc::ParseIceServersOrError(servers, &stunServers, &turnServers);
      if (!error.ok() || !_standalone || _transport->internal() == nullptr) {
        return;
      }
      _standalone->allocator->SetConfiguration(stunServers, turnServers, 0, webrtc::NO_PRUNE);
      _standalone->allocator->SetCandidateFilter(policy == webrtc::PeerConnectionInterface::kRelay ? webrtc::CF_RELAY
                                                                                                   : webrtc::CF_ALL);
      _transport->internal()->MaybeStartGathering();
    });
    if (!error.ok()) {
      throw RTCException(error);
    }
    SurfaceLiveStates();
  }

  void RTCIceTransport::Start(const std::string &usernameFragment, const std::string &password, webrtc::IceRole role) {
    bool newRemoteAgent = false;
    {
      const std::scoped_lock lock(_mutex);
      if (_startedRole && *_startedRole != role) {
        throw RTCException(webrtc::RTCErrorType::INVALID_STATE, "The transport started with another role");
      }
      _startedRole = role;
      const IceCredentials remote{.usernameFragment = usernameFragment, .password = password};
      newRemoteAgent = _remoteParameters && *_remoteParameters != remote;
      _remoteParameters = remote;
      _roleKnown = true;
      if (newRemoteAgent) {
        _remoteCandidates.clear();
      }
    }
    BlockingCallOn(_factory->workerThread(), [&]() {
      auto *internal = _transport->internal();
      const bool stoppedMeanwhile = internal == nullptr;
      if (stoppedMeanwhile) {
        return;
      }
      if (newRemoteAgent) {
        internal->RemoveAllRemoteCandidates();
      }
      internal->SetIceRole(role);
      internal->SetRemoteIceParameters(webrtc::IceParameters(usernameFragment, password, false));
    });
    SurfaceLiveStates();
  }

  void RTCIceTransport::AddStandaloneRemoteCandidate(const std::string &candidate, const std::string &sdpMid,
                                                     int sdpMLineIndex,
                                                     const std::optional<std::string> &usernameFragment) {
    IceCandidateInit init(sdpMid, sdpMLineIndex, usernameFragment);
    init.candidate = candidate;
    webrtc::SdpParseError error;
    auto parsed = webrtc::IceCandidate::Create(sdpMid, sdpMLineIndex, candidate, &error);
    if (!parsed) {
      throw RTCException(webrtc::RTCErrorType::INTERNAL_ERROR,
                         "Failed to parse the ICE candidate: " + error.description);
    }
    AddRemoteCandidate(init);
    BlockingCallOn(_factory->workerThread(), [&]() {
      if (auto *internal = _transport->internal()) {
        internal->AddRemoteCandidate(parsed->candidate());
      }
    });
    SurfaceLiveStates();
  }

  bool RTCIceTransport::Stopped() {
    const std::scoped_lock lock(_mutex);
    return _stopped;
  }

  Binding::UnboundMailboxId RTCIceTransport::StopStandalone() {
    {
      const std::scoped_lock lock(_mutex);
      _stopped = true;
      _state = webrtc::IceTransportState::kClosed;
    }
    BlockingCallOn(_factory->workerThread(), [this]() RTC_RUN_ON(_factory->workerThread()) {
      if (_standalone) {
        _subscribed = nullptr;
        _standalone->Stop();
      }
    });
    const auto unbound = Unbind();
    _surfacedState.Clear();
    _surfacedGatheringState.Clear();
    _surfacedPair.Clear();
    return unbound;
  }

  void RTCIceTransport::SurfaceLiveStates() {
    // spec: start(), gather() and addRemoteCandidate() change the states synchronously
    BlockingCallOn(_factory->workerThread(),
                   [this]() RTC_RUN_ON(_factory->workerThread()) { TakeSnapshot(Pin::kNone); });
    const std::scoped_lock lock(_mutex);
    _surfacedState.Show(_state);
    _surfacedGatheringState.Show(_gatheringState);
  }

} // namespace python_webrtc
