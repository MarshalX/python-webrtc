//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <memory>
#include <utility>
#include <vector>

#include "../../utils/libwebrtc_thread.h"
#include "../peer_connection_factory.h"

namespace python_webrtc {

  template <typename T, typename U>
  std::shared_ptr<T> RTCPeerConnection::Wrap(webrtc::scoped_refptr<U> object) {
    if (!_factory->IsCurrent()) {
      return BlockingCallOn(_factory->signalingThread(), [&]() { return Wrap<T>(std::move(object)); });
    }
    auto [wrapper, added] = _wrappers.FindOrCreate<T>(_factory, object);
    if (added) {
      Adopt(wrapper);
    }
    return wrapper;
  }

  template <typename T, typename U>
  std::vector<std::shared_ptr<T>>
  RTCPeerConnection::SyncWithCurrent(const std::vector<webrtc::scoped_refptr<U>> &objects) {
    if (!_factory->IsCurrent()) {
      return BlockingCallOn(_factory->signalingThread(), [&]() { return SyncWithCurrent<T>(objects); });
    }
    auto result = _wrappers.KeepOnly<T>(_factory, objects);
    for (const auto &wrapper : result) {
      Adopt(wrapper);
    }
    return result;
  }

  template <typename T, typename U>
  std::vector<std::shared_ptr<T>>
  RTCPeerConnection::WrapWithoutKeeping(const std::vector<webrtc::scoped_refptr<U>> &objects) {
    std::vector<std::shared_ptr<T>> result;
    for (const auto &object : objects) {
      auto wrapper = T::registry().GetOrCreate(_factory, object);
      Adopt(wrapper);
      result.push_back(std::move(wrapper));
    }
    return result;
  }

  void RTCPeerConnection::Adopt(const std::shared_ptr<RTCRtpSender> &sender) {
    sender->SetConnection(weak_from_this());
  }

  void RTCPeerConnection::Adopt(const std::shared_ptr<RTCRtpReceiver> &receiver) {
    receiver->SetConnection(weak_from_this());
    receiver->GetTrack()->Inherit(*this);
  }

  void RTCPeerConnection::Adopt(const std::shared_ptr<RTCRtpTransceiver> &transceiver) {
    transceiver->SetConnection(weak_from_this());
    Adopt(transceiver->GetSender());
    Adopt(transceiver->GetReceiver());
  }

  void RTCPeerConnection::Adopt(const std::shared_ptr<RTCDataChannel> &channel) {
    channel->Inherit(*this);
    channel->SetMaxMessageSizeGetter([weak = weak_from_this()]() -> std::optional<double> {
      auto self = weak.lock();
      auto size = self ? self->_maxMessageSizeForSend.load() : kNoMaxMessageSize;
      return std::isnan(size) ? std::nullopt : std::optional<double>(size);
    });
    channel->SetClosedCallback([weak = weak_from_this(), key = channel->channel().get()]() {
      if (auto self = weak.lock()) {
        self->ForgetChannel(key);
      }
    });
  }

  void RTCPeerConnection::Adopt(const std::shared_ptr<RTCSctpTransport> &sctp) {
    sctp->Inherit(*this);
    auto lastKnown = std::make_shared<std::optional<double>>();
    sctp->SetMaxMessageSizeGetter(
        [weak = weak_from_this(), transport = sctp->transport().get(), lastKnown]() -> std::optional<double> {
          auto self = weak.lock();
          return self ? self->MaxMessageSizeOf(transport, *lastKnown) : std::nullopt;
        });
  }

  std::vector<std::shared_ptr<RTCRtpTransceiver>> RTCPeerConnection::GetTransceivers() {
    if (auto pc = connection()) {
      return SyncWithCurrent<RTCRtpTransceiver>(pc->GetTransceivers());
    }
    auto closed = closedConnection();
    return closed ? WrapWithoutKeeping<RTCRtpTransceiver>(closed->GetTransceivers())
                  : std::vector<std::shared_ptr<RTCRtpTransceiver>>();
  }

  std::vector<std::shared_ptr<RTCRtpSender>> RTCPeerConnection::GetSenders() {
    if (auto pc = connection()) {
      return SyncWithCurrent<RTCRtpSender>(pc->GetSenders());
    }
    // spec: the transceivers of a closed connection are stopped, which leaves no senders and receivers
    return {};
  }

  std::vector<std::shared_ptr<RTCRtpReceiver>> RTCPeerConnection::GetReceivers() {
    if (auto pc = connection()) {
      return SyncWithCurrent<RTCRtpReceiver>(pc->GetReceivers());
    }
    return {};
  }

  template std::shared_ptr<RTCRtpTransceiver>
      RTCPeerConnection::Wrap<RTCRtpTransceiver>(webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>);
  template std::shared_ptr<RTCRtpSender>
      RTCPeerConnection::Wrap<RTCRtpSender>(webrtc::scoped_refptr<webrtc::RtpSenderInterface>);
  template std::shared_ptr<RTCRtpReceiver>
      RTCPeerConnection::Wrap<RTCRtpReceiver>(webrtc::scoped_refptr<webrtc::RtpReceiverInterface>);
  template std::shared_ptr<RTCDataChannel>
      RTCPeerConnection::Wrap<RTCDataChannel>(webrtc::scoped_refptr<webrtc::DataChannelInterface>);

} // namespace python_webrtc
