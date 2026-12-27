//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_RTP_RECEIVER_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_RTP_RECEIVER_H_

#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <tuple>
#include <vector>

#include <api/rtp_receiver_interface.h>
#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include "../exceptions.h"
#include "../media/frame_transformer_bridge.h"
#include "../utils/mailbox.h"
#include "../utils/native_object.h"
#include "media_stream_track.h"
#include "peer_connection_factory.h"
#include "registry.h"
#include "rtc_dtls_transport.h"

namespace python_webrtc {

  class RTCPeerConnection;

  class RTCRtpReceiver : public webrtc::RtpReceiverObserverInterface, public NativeObject<RTCRtpReceiver> {
  public:
    static constexpr const char *kName = "RTCRtpReceiver";

    using IsSynchronizationSource = bool;
    using SourceId = uint32_t;
    using UnixTimestampMs = double;
    using RtpTimestamp = uint32_t;
    using AudioLevelInMinusDbov = std::optional<int>;
    using Source = std::tuple<IsSynchronizationSource, SourceId, UnixTimestampMs, RtpTimestamp, AudioLevelInMinusDbov>;

    explicit RTCRtpReceiver(std::shared_ptr<PeerConnectionFactory> factory,
                            webrtc::scoped_refptr<webrtc::RtpReceiverInterface> receiver);

    ~RTCRtpReceiver() override;

    RTCRtpReceiver(const RTCRtpReceiver &) = delete;
    RTCRtpReceiver &operator=(const RTCRtpReceiver &) = delete;

    static void Init(pybind11::module &m);

    static Registry<RTCRtpReceiver, webrtc::RtpReceiverInterface> &registry();

    webrtc::scoped_refptr<webrtc::RtpReceiverInterface> receiver() { return _receiver; }

    void OnFirstPacketReceived(webrtc::MediaType mediaType) override RTC_RUN_ON(_factory->signalingThread());

    void OnFirstPacketReceivedAfterReceptiveChange(webrtc::MediaType mediaType) override
        RTC_RUN_ON(_factory->signalingThread());

    void SetConnection(std::weak_ptr<RTCPeerConnection> connection);

    std::shared_ptr<MediaStreamTrack> GetTrack();

    std::optional<std::shared_ptr<RTCDtlsTransport>> GetTransport();

    webrtc::RtpParameters GetParameters();

    std::optional<double> GetJitterBufferTargetMs();

    void SetJitterBufferTargetMs(std::optional<double> targetMs);

    void GetStats(std::shared_ptr<Mailbox> mailbox, uint64_t token);

    // libwebrtc: the sources of the last 10 seconds, the most recent first
    std::vector<Source> GetSources();

    static std::optional<webrtc::RtpCapabilities> GetCapabilities(const std::string &kind);

    std::shared_ptr<RtpTransform> GetTransform() { return _transform.Get(); }

    std::shared_ptr<RtpTransform> SetTransform(const std::shared_ptr<RtpTransform> &transform);

    void ReleaseTransform() { _transform.Release(); }

  private:
    std::shared_ptr<RTCPeerConnection> GetConnection();

    FrameSource TransformSource();

    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::RtpReceiverInterface> _receiver;
    // spec: a receiver has the same track for its whole life
    const std::shared_ptr<MediaStreamTrack> _track;

    std::mutex _mutex;
    std::weak_ptr<RTCPeerConnection> _connection RTC_GUARDED_BY(_mutex);
    std::shared_ptr<RTCDtlsTransport> _transport RTC_GUARDED_BY(_mutex);
    std::optional<double> _jitterBufferTargetMs RTC_GUARDED_BY(_mutex);
    TransformSlot _transform;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_RTP_RECEIVER_H_
