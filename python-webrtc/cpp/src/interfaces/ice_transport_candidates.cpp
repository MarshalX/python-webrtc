//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_ice_transport.h"

#include <algorithm>
#include <cstddef>
#include <optional>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "../utils/libwebrtc_thread.h"
#include "../utils/parking.h"

namespace python_webrtc {

  namespace {

    std::optional<IceCandidateInit> findSignaled(const std::vector<IceCandidateInit> &signaled,
                                                 const webrtc::Candidate &candidate) {
      for (const auto &known : signaled) {
        webrtc::SdpParseError error;
        auto parsed = webrtc::IceCandidate::Create(known.sdpMid, known.sdpMLineIndex, known.candidate, &error);
        if (parsed && parsed->candidate().address().port() == candidate.address().port() &&
            parsed->candidate().protocol() == candidate.protocol()) {
          return known;
        }
      }
      return std::nullopt;
    }

    void resolveSignaled(IceCandidatePair &pair, const std::vector<IceCandidateInit> &signaled) {
      if (!pair.remoteIsPeerReflexive) {
        return;
      }
      auto &remote = pair.remote;
      webrtc::SdpParseError error;
      auto parsed = webrtc::IceCandidate::Create(remote.sdpMid, remote.sdpMLineIndex, remote.candidate, &error);
      if (auto known = parsed ? findSignaled(signaled, parsed->candidate()) : std::nullopt) {
        remote = *known;
        pair.remoteIsPeerReflexive = false;
      }
    }

    void addCandidate(std::vector<IceCandidateInit> &candidates, const IceCandidateInit &candidate) {
      if (candidate.candidate.empty()) {
        return;
      }
      for (const auto &known : candidates) {
        if (known.candidate == candidate.candidate) {
          return;
        }
      }
      candidates.push_back(candidate);
    }

    std::string keyOf(const std::optional<IceCandidatePair> &pair) {
      return pair ? pair->local.candidate + "|" + pair->remote.candidate : std::string();
    }

  } // namespace

  void RTCIceTransport::AddLocalCandidate(const IceCandidateInit &candidate) {
    const std::scoped_lock lock(_mutex);
    addCandidate(_localCandidates, candidate);
  }

  void RTCIceTransport::AddRemoteCandidate(const IceCandidateInit &candidate) {
    std::vector<IceCandidateInit> signaled;
    {
      const std::scoped_lock lock(_mutex);
      addCandidate(_remoteCandidates, candidate);
      signaled = _remoteCandidates;
    }
    _surfacedPair.Update([&signaled](std::optional<IceCandidatePair> &shown) {
      if (shown) {
        resolveSignaled(*shown, signaled);
      }
    });
  }

  std::vector<IceCandidateInit> RTCIceTransport::GetLocalCandidates() {
    const std::scoped_lock lock(_mutex);
    if (_standalone && IsBound()) {
      const auto surfaced = static_cast<std::ptrdiff_t>(std::min(_surfacedLocalCandidates, _localCandidates.size()));
      return {_localCandidates.begin(), _localCandidates.begin() + surfaced};
    }
    return _localCandidates;
  }

  void RTCIceTransport::SurfaceLocalCandidate() {
    const std::scoped_lock lock(_mutex);
    ++_surfacedLocalCandidates;
  }

  std::vector<IceCandidateInit> RTCIceTransport::GetRemoteCandidates() {
    const std::scoped_lock lock(_mutex);
    return _remoteCandidates;
  }

  std::optional<IceCandidateInit> RTCIceTransport::FindSignaledByPortAndProtocol(const webrtc::Candidate &candidate) {
    const std::scoped_lock lock(_mutex);
    return findSignaled(_remoteCandidates, candidate);
  }

  std::vector<IceCandidateInit> RTCIceTransport::SignaledCandidates() {
    const std::scoped_lock lock(_mutex);
    return _remoteCandidates;
  }

  std::optional<IceCandidatePair> RTCIceTransport::GetSelectedCandidatePair() {
    {
      const std::scoped_lock lock(_mutex);
      if (_stopped) {
        return std::nullopt;
      }
    }
    return _surfacedPair.Read(IsBound(), [this]() { return ReadSelectedCandidatePair(); });
  }

  std::optional<IceCandidatePair> RTCIceTransport::ReadSelectedCandidatePair() {
    std::optional<IceCandidatePair> result;
    BlockingCallOn(_factory->workerThread(), [&]() {
      auto *internal = _transport ? _transport->internal() : nullptr;
      auto pair = internal ? internal->GetSelectedCandidatePair() : std::nullopt;
      if (!pair) {
        return;
      }
      auto mid = internal->transport_name();
      auto local = webrtc::CreateIceCandidate(mid, 0, pair->local_candidate());
      auto remote = webrtc::CreateIceCandidate(mid, 0, pair->remote_candidate());
      auto signaled =
          pair->remote_candidate().is_prflx() ? FindSignaledByPortAndProtocol(pair->remote_candidate()) : std::nullopt;
      result = IceCandidatePair{
          .local = IceCandidateInit(*local),
          .remote = signaled ? *signaled : IceCandidateInit(*remote),
          .remoteIsPeerReflexive = pair->remote_candidate().is_prflx() && !signaled,
      };
    });
    return result;
  }

  void RTCIceTransport::EmitSelectedPairIfChanged() {
    auto pair = ReadSelectedCandidatePair();
    {
      const std::scoped_lock lock(_mutex);
      if (keyOf(pair) == keyOf(_selectedPair)) {
        return;
      }
      if (pair) {
        _surfacedPair.KeepShowing(IsBound(), _selectedPair);
      }
      _selectedPair = pair;
    }
    if (pair) {
      Parking::StopHereIfHeld("ice.pairchanged");
      Emit("selectedcandidatepairchange", *pair);
    }
  }

  void RTCIceTransport::SurfaceSelectedPair(std::optional<IceCandidatePair> pair) {
    if (pair) {
      resolveSignaled(*pair, SignaledCandidates());
    }
    _surfacedPair.Show(std::move(pair));
  }

} // namespace python_webrtc
