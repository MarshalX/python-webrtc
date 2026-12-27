//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <algorithm>
#include <cmath>
#include <limits>
#include <memory>
#include <optional>
#include <string>
#include <utility>

#include <pc/session_description.h>

#include "../../utils/libwebrtc_thread.h"
#include "../../utils/parking.h"
#include "../peer_connection_factory.h"

namespace python_webrtc {

  // libwebrtc: the max-message-size of its descriptions
  static constexpr double kLocalMaxMessageSize = 256 * 1024;
  // spec: what a description without a max-message-size means (RFC 8841)
  static constexpr double kDefaultRemoteMaxMessageSize = 65536;
  // spec: a max-message-size of 0 (RFC 8841)
  static constexpr double kUnlimited = 0;

  std::shared_ptr<RTCDataChannel>
  // NOLINTNEXTLINE(readability-function-size): the members of RTCDataChannelInit
  RTCPeerConnection::CreateDataChannel(const std::string &label, bool ordered, std::optional<int> maxPacketLifeTime,
                                       std::optional<int> maxRetransmits, const std::string &protocol, bool negotiated,
                                       std::optional<int> id, webrtc::Priority priority) {
    auto pc = connection();
    if (!pc || pc->signaling_state() == SignalingState::kClosed) {
      throw RTCException(closedError("createDataChannel"));
    }

    webrtc::DataChannelInit init;
    init.ordered = ordered;
    init.maxRetransmitTime = maxPacketLifeTime;
    init.maxRetransmits = maxRetransmits;
    init.protocol = protocol;
    init.negotiated = negotiated;
    init.id = id.value_or(-1);
    init.priority = webrtc::PriorityValue(priority);

    std::shared_ptr<RTCDataChannel> channel;
    // libwebrtc: a channel closed before it's observed drops what it received, so the task that creates it wraps it
    auto error = BlockingCallOn(_factory->signalingThread(), [&]() {
      auto result = pc->CreateDataChannelOrError(label, &init);
      if (!result.ok()) {
        return result.MoveError();
      }
      channel = Wrap<RTCDataChannel>(result.MoveValue());
      return webrtc::RTCError::OK();
    });
    if (!error.ok()) {
      // spec: an id in use, no id left and too many channels are an OperationError
      throw RTCException(error.type() == webrtc::RTCErrorType::INVALID_STATE
                             ? error.type()
                             : webrtc::RTCErrorType::UNSUPPORTED_OPERATION,
                         error.message());
    }
    return channel;
  }

  void RTCPeerConnection::OnDataChannel(webrtc::scoped_refptr<webrtc::DataChannelInterface> dataChannel) {
    AssertRunsOn(_factory->signalingThread());
    auto channel = Wrap<RTCDataChannel>(dataChannel);
    channel->OnAnnounced();
    Emit("datachannel", channel);
    Parking::StopHereIfHeld("connection.datachannel");
  }

  void RTCPeerConnection::ForgetChannel(webrtc::DataChannelInterface *channel) {
    _wrappers.ForgetChannel(channel);
  }

  std::optional<std::shared_ptr<RTCSctpTransport>> RTCPeerConnection::GetSctp() {
    if (!_factory->IsCurrent()) {
      return BlockingCallOn(_factory->signalingThread(), [this]() { return GetSctp(); });
    }
    AssertRunsOn(_factory->signalingThread());
    auto pc = connection();
    auto transport = pc ? pc->GetSctpTransport() : nullptr;
    if (!transport) {
      return {};
    }

    auto wrapper = RTCSctpTransport::registry().GetOrCreate(_factory, transport);
    if (_wrappers.SetSctp(wrapper)) {
      Adopt(wrapper);
    }
    return wrapper;
  }

  namespace {

    double NegotiatedMaxMessageSize(const webrtc::PeerConnectionInterface &pc) {
      auto sctpSize = [](const webrtc::SessionDescriptionInterface *description) -> std::optional<int> {
        if (!description) {
          return {};
        }
        for (const auto &content : description->description()->contents()) {
          const auto *sctp = content.media_description() ? content.media_description()->as_sctp() : nullptr;
          if (sctp && !content.rejected) {
            return sctp->max_message_size();
          }
        }
        return {};
      };
      const double canSendSize = sctpSize(pc.current_local_description()).value_or(kLocalMaxMessageSize);
      const double remoteSize = sctpSize(pc.current_remote_description()).value_or(kDefaultRemoteMaxMessageSize);
      if (remoteSize == kUnlimited && canSendSize == kUnlimited) {
        return std::numeric_limits<double>::infinity();
      }
      if (remoteSize == kUnlimited || canSendSize == kUnlimited) {
        return std::max(remoteSize, canSendSize);
      }
      return std::min(remoteSize, canSendSize);
    }

  } // namespace

  std::optional<double> RTCPeerConnection::MaxMessageSizeOf(const webrtc::SctpTransportInterface *transport,
                                                            std::optional<double> &lastKnown) {
    auto pc = connection();
    if (!pc) {
      // spec: close() leaves [[MaxMessageSize]]
      return BlockingCallOn(_factory->signalingThread(), [&lastKnown]() { return lastKnown; });
    }
    return BlockingCallOn(_factory->signalingThread(), [&pc, transport, &lastKnown]() -> std::optional<double> {
      if (pc->GetSctpTransport().get() == transport) {
        lastKnown = NegotiatedMaxMessageSize(*pc);
      }
      return lastKnown;
    });
  }

  void RTCPeerConnection::UpdateMaxMessageSize(const SctpTransports &sctp) {
    auto pc = connection();
    if (!pc) {
      return;
    }
    _maxMessageSizeForSend = sctp.sctp ? NegotiatedMaxMessageSize(*pc) : kNoMaxMessageSize;
  }

} // namespace python_webrtc
