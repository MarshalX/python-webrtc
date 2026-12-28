//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_RTP_SENDER_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_RTP_SENDER_H_

#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include <api/rtp_sender_interface.h>
#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include "../enums/enums.h"
#include "../exceptions.h"
#include "../media/frame_transformer_bridge.h"
#include "../utils/mailbox.h"
#include "../utils/native_object.h"
#include "media_stream_track.h"
#include "peer_connection_factory.h"
#include "registry.h"
#include "rtc_dtls_transport.h"
#include "rtc_dtmf_sender.h"

namespace python_webrtc {

  class RTCPeerConnection;

  class RTCRtpSender : public NativeObject<RTCRtpSender> {
  public:
    static constexpr const char *kName = "RTCRtpSender";

    explicit RTCRtpSender(std::shared_ptr<PeerConnectionFactory> factory,
                          webrtc::scoped_refptr<webrtc::RtpSenderInterface> sender);

    static void Init(pybind11::module &m);

    static Registry<RTCRtpSender, webrtc::RtpSenderInterface> &registry();

    webrtc::scoped_refptr<webrtc::RtpSenderInterface> sender() { return _sender; }

    void SetConnection(std::weak_ptr<RTCPeerConnection> connection);

    std::shared_ptr<RTCPeerConnection> GetConnection();

    std::optional<std::shared_ptr<MediaStreamTrack>> GetTrack();

    void SetKnownTrack(std::shared_ptr<MediaStreamTrack> track);

    std::optional<std::shared_ptr<RTCDtlsTransport>> GetTransport();

    webrtc::MediaType GetKind();

    std::shared_ptr<RTCDTMFSender> GetDtmf();

    webrtc::RtpParameters GetParameters();

    void SetParameters(std::shared_ptr<Mailbox> mailbox, uint64_t token, const webrtc::RtpParameters &parameters);

    std::optional<webrtc::RtpParameters> GetLastParameters();

    void ExpireParameters(const std::optional<std::string> &onlyOfTransactionId);

    void ClearParameters();

    using TrackIsUsable = bool;

    TrackIsUsable ReplaceTrack(std::optional<std::reference_wrapper<MediaStreamTrack>> track);

    void SetStreams(const std::vector<std::string> &streamIds);

    void GetStats(std::shared_ptr<Mailbox> mailbox, uint64_t token);

    bool IsTransceiverStoppingOrGone();

    static std::optional<webrtc::RtpCapabilities> GetCapabilities(const std::string &kind);

    std::shared_ptr<RtpTransform> GetTransform() { return _transform.Get(); }

    std::shared_ptr<RtpTransform> SetTransform(const std::shared_ptr<RtpTransform> &transform);

    void ReleaseTransform() { _transform.Release(); }

  private:
    FrameSource TransformSource();

    std::function<TransceiverState()> TransceiverStateGetter() RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);

    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::RtpSenderInterface> _sender;

    std::mutex _mutex;
    std::weak_ptr<RTCPeerConnection> _connection RTC_GUARDED_BY(_mutex);
    std::optional<std::shared_ptr<MediaStreamTrack>> _knownTrack RTC_GUARDED_BY(_mutex);
    std::shared_ptr<RTCDtlsTransport> _transport RTC_GUARDED_BY(_mutex);
    std::shared_ptr<RTCDTMFSender> _dtmf RTC_GUARDED_BY(_mutex);
    std::optional<webrtc::RtpParameters> _lastParameters RTC_GUARDED_BY(_mutex);
    bool _lastParametersExpired RTC_GUARDED_BY(_mutex) = false;
    TransformSlot _transform;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_RTP_SENDER_H_
