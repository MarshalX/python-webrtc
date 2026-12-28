//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "sframe_packetization.h"

#include <algorithm>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include <api/rtp_parameters.h>
#include <media/base/media_constants.h>
#include <pc/session_description.h>

#include "../../media/sframe_transform.h"
#include "../../utils/libwebrtc_thread.h"
#include "../rtc_rtp_receiver.h"
#include "../rtc_rtp_sender.h"
#include "rtc_peer_connection.h"

namespace python_webrtc {

  namespace {

    bool isSFrame(const std::shared_ptr<RtpTransform> &transform) {
      return dynamic_cast<const SFrameTransform *>(transform.get()) != nullptr;
    }

    bool sframeVideo(const webrtc::RtpTransceiverInterface &transceiver) {
      if (transceiver.media_type() != webrtc::MediaType::VIDEO || transceiver.stopping()) {
        return false;
      }
      auto sender = RTCRtpSender::registry().Find(transceiver.sender().get());
      auto receiver = RTCRtpReceiver::registry().Find(transceiver.receiver().get());
      return (sender && isSFrame(sender->GetTransform())) || (receiver && isSFrame(receiver->GetTransform()));
    }

    using Transceiver = webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>;

    // libwebrtc: in an offer, transceivers without a mid take the free sections in order
    std::map<std::string, Transceiver> transceiversByMid(const std::vector<Transceiver> &transceivers,
                                                         const webrtc::SessionDescription &description, bool offer) {
      std::map<std::string, Transceiver> byMid;
      std::vector<Transceiver> unassigned;
      for (const auto &transceiver : transceivers) {
        if (auto mid = transceiver->mid()) {
          byMid.emplace(*mid, transceiver);
        } else if (!transceiver->stopping()) {
          unassigned.push_back(transceiver);
        }
      }
      if (!offer) {
        return byMid;
      }
      auto next = unassigned.begin();
      for (const auto &content : description.contents()) {
        const auto *media = content.media_description();
        if (next == unassigned.end()) {
          break;
        }
        if (content.rejected || byMid.contains(content.mid()) || media == nullptr ||
            (media->type() != webrtc::MediaType::AUDIO && media->type() != webrtc::MediaType::VIDEO)) {
          continue;
        }
        if (media->type() != (*next)->media_type()) {
          break;
        }
        byMid.emplace(content.mid(), *next++);
      }
      return byMid;
    }

    bool hasDependencyDescriptor(const webrtc::MediaContentDescription &media) {
      return std::ranges::any_of(media.rtp_header_extensions(), [](const webrtc::RtpExtension &extension) {
        // NOLINTNEXTLINE(cppcoreguidelines-pro-bounds-array-to-pointer-decay): libwebrtc's URIs are char arrays
        return extension.uri == webrtc::RtpExtension::kDependencyDescriptorUri;
      });
    }

    bool isRaw(const webrtc::Codec &codec) {
      return codec.packetization == webrtc::kPacketizationParamRaw;
    }

    bool offeredRaw(const webrtc::SessionDescriptionInterface *offer, const std::string &mid,
                    const webrtc::Codec &codec) {
      const auto *content = offer != nullptr ? offer->description()->GetContentByName(mid) : nullptr;
      if (content == nullptr || content->media_description() == nullptr) {
        return false;
      }
      return std::ranges::any_of(content->media_description()->codecs(), [&](const webrtc::Codec &offered) {
        return offered.id == codec.id && isRaw(offered);
      });
    }

  } // namespace

  bool needsRawPacketization(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc) {
    return std::ranges::any_of(pc->GetTransceivers(),
                               [](const auto &transceiver) { return sframeVideo(*transceiver); });
  }

  void RTCPeerConnection::PacketizeSFrameVideoRaw(webrtc::SessionDescriptionInterface &description) {
    AssertRunsOn(_factory->signalingThread());
    auto pc = connection();
    if (!pc) {
      return;
    }
    const bool offer = description.GetType() == webrtc::SdpType::kOffer;
    const auto *remoteOffer = offer ? nullptr : pc->remote_description();
    for (const auto &[mid, transceiver] : transceiversByMid(pc->GetTransceivers(), *description.description(), offer)) {
      auto *content = description.description()->GetContentByName(mid);
      if (content == nullptr || content->rejected || !sframeVideo(*transceiver)) {
        continue;
      }
      auto *media = content->media_description();
      // libwebrtc: raw packetization doesn't tell key frames, so the dependency descriptor has to
      if (!hasDependencyDescriptor(*media)) {
        continue;
      }
      auto codecs = media->codecs();
      for (auto &codec : codecs) {
        if (codec.IsMediaCodec() && (offer || offeredRaw(remoteOffer, mid, codec))) {
          codec.packetization = std::string(webrtc::kPacketizationParamRaw);
        }
      }
      media->set_codecs(codecs);
    }
  }

} // namespace python_webrtc
