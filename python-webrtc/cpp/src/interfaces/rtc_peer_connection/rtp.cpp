//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <algorithm>
#include <set>
#include <type_traits>

#include <absl/strings/match.h>
#include <media/base/media_constants.h>
#include <pc/session_description.h>

#include "../../utils/libwebrtc_thread.h"
#include "../peer_connection_factory.h"

namespace python_webrtc {

  namespace {

    template <typename T>
    webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>
    transceiverOf(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                  const webrtc::scoped_refptr<T> &endpoint) {
      for (const auto &transceiver : pc->GetTransceivers()) {
        if constexpr (std::is_same_v<T, webrtc::RtpSenderInterface>) {
          if (transceiver->sender() == endpoint) {
            return transceiver;
          }
        } else if (transceiver->receiver() == endpoint) {
          return transceiver;
        }
      }
      return nullptr;
    }

    const webrtc::MediaContentDescription *
    acceptedContent(const webrtc::SessionDescriptionInterface *description,
                    const webrtc::scoped_refptr<webrtc::RtpTransceiverInterface> &transceiver) {
      auto mid = transceiver ? transceiver->mid() : std::nullopt;
      const auto *content =
          mid && (description != nullptr) ? description->description()->GetContentByName(*mid) : nullptr;
      return (content != nullptr) && !content->rejected ? content->media_description() : nullptr;
    }

    bool isSupported(const webrtc::Codec &codec, const webrtc::RtpCapabilities &capabilities, webrtc::MediaType kind) {
      return std::ranges::any_of(capabilities.codecs, [&](const auto &capability) {
        return absl::EqualsIgnoreCase(capability.name, codec.name) && capability.clock_rate == codec.clockrate &&
               (kind != webrtc::MediaType::AUDIO ||
                static_cast<size_t>(capability.num_channels.value_or(1)) == codec.channels);
      });
    }

    std::vector<webrtc::RtpCodecParameters> usableCodecs(const webrtc::MediaContentDescription &content,
                                                         const webrtc::RtpCapabilities &capabilities) {
      std::set<int> kept;
      for (const auto &codec : content.codecs()) {
        if (codec.GetResiliencyType() != webrtc::Codec::ResiliencyType::kRtx &&
            isSupported(codec, capabilities, content.type())) {
          kept.insert(codec.id);
        }
      }
      std::vector<webrtc::RtpCodecParameters> codecs;
      for (const auto &codec : content.codecs()) {
        int retransmitted = 0;
        const bool rtx = codec.GetResiliencyType() == webrtc::Codec::ResiliencyType::kRtx;
        const auto *associatedParam = static_cast<const char *>(webrtc::kCodecParamAssociatedPayloadType);
        if (rtx ? codec.GetParam(associatedParam, &retransmitted) && kept.contains(retransmitted)
                : kept.contains(codec.id)) {
          codecs.push_back(codec.ToCodecParameters());
        }
      }
      return codecs;
    }

  } // namespace

  TransceiverState
  RTCPeerConnection::ShownTransceiver(RTCRtpSender &sender,
                                      const webrtc::scoped_refptr<webrtc::RtpTransceiverInterface> &transceiver) {
    const auto shown = IsBound() ? _descriptionViews.TransceiverOf(sender) : DescriptionViews::ShownTransceiver();
    if (shown.state) {
      return *shown.state;
    }
    auto pc = connection();
    auto current = BlockingCallOn(_factory->signalingThread(), [&]() {
      auto found = transceiver;
      if (!found && pc) {
        found = transceiverOf(pc, sender.sender());
      }
      return found ? TransceiverState::Of(*found) : TransceiverState::Gone();
    });
    const bool addedAfterSnapshot = shown.showsSnapshot && !current.stopped;
    if (addedAfterSnapshot) {
      return {.stopping = current.stopping};
    }
    return current;
  }

  void RTCPeerConnection::ExpireParameters() {
    for (const auto &sender : _wrappers.Senders()) {
      sender->ExpireParameters(std::nullopt);
    }
  }

  void RTCPeerConnection::ShowStopping(const RTCRtpSender &sender) {
    _descriptionViews.ChangeTransceivers([&](DescriptionViews::TransceiverView &view) {
      if (view.sender.get() == &sender) {
        view.state.stopping = true;
      }
    });
  }

  template <typename T>
  std::vector<webrtc::RtpCodecParameters>
  RTCPeerConnection::NegotiatedCodecsOf(const webrtc::scoped_refptr<T> &endpoint) {
    constexpr bool sending = std::is_same_v<T, webrtc::RtpSenderInterface>;
    auto pc = connection();
    if (!pc) {
      return {};
    }
    return BlockingCallOn(_factory->signalingThread(), [&]() {
      const auto transceiver = transceiverOf(pc, endpoint);
      const auto *content =
          acceptedContent(sending ? pc->current_remote_description() : pc->current_local_description(), transceiver);
      if (content == nullptr) {
        return std::vector<webrtc::RtpCodecParameters>();
      }
      auto factory = _factory->factory();
      return usableCodecs(*content, sending ? factory->GetRtpSenderCapabilities(content->type())
                                            : factory->GetRtpReceiverCapabilities(content->type()));
    });
  }

  std::vector<webrtc::RtpCodecParameters>
  RTCPeerConnection::NegotiatedCodecs(const webrtc::scoped_refptr<webrtc::RtpSenderInterface> &sender) {
    return NegotiatedCodecsOf(sender);
  }

  std::vector<webrtc::RtpCodecParameters>
  RTCPeerConnection::NegotiatedCodecs(const webrtc::scoped_refptr<webrtc::RtpReceiverInterface> &receiver) {
    return NegotiatedCodecsOf(receiver);
  }

  std::vector<webrtc::RtpExtension>
  RTCPeerConnection::NegotiatedHeaderExtensions(const webrtc::scoped_refptr<webrtc::RtpReceiverInterface> &receiver) {
    auto pc = connection();
    if (!pc) {
      return {};
    }
    return BlockingCallOn(_factory->signalingThread(), [&]() {
      const auto *content = acceptedContent(pc->current_local_description(), transceiverOf(pc, receiver));
      return content ? content->rtp_header_extensions() : std::vector<webrtc::RtpExtension>();
    });
  }

} // namespace python_webrtc
