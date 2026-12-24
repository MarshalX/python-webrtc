//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_rtp_sender.h"

#include <algorithm>
#include <memory>
#include <utility>

#include <pybind11/stl.h>

#include "../enums/enums.h"
#include "../media/relayed_video_track.h"
#include "../utils/gil.h"
#include "rtc_peer_connection/rtc_peer_connection.h"

namespace python_webrtc {

  namespace {

    // only the encoding members setParameters may change, the rest keep their current values
    void applySettable(const webrtc::RtpEncodingParameters &requested, webrtc::RtpEncodingParameters &current) {
      current.active = requested.active;
      current.request_key_frame = requested.request_key_frame;
      current.max_bitrate_bps = requested.max_bitrate_bps;
      current.max_framerate = requested.max_framerate;
      current.scale_resolution_down_by = requested.scale_resolution_down_by;
      current.scalability_mode = requested.scalability_mode;
      current.bitrate_priority = requested.bitrate_priority;
      current.network_priority = requested.network_priority;
      current.adaptive_ptime = requested.adaptive_ptime;
      current.codec = requested.codec;
    }

  } // namespace

  RTCRtpSender::RTCRtpSender(std::shared_ptr<PeerConnectionFactory> factory,
                             webrtc::scoped_refptr<webrtc::RtpSenderInterface> sender)
      : _factory(std::move(factory)), _sender(std::move(sender)) {}

  void RTCRtpSender::Init(pybind11::module &m) {
    pybind11::class_<RTCRtpSender, std::shared_ptr<RTCRtpSender>>(m, "RTCRtpSender")
        .def_property_readonly("_id", &RTCRtpSender::Id)
        .def_property_readonly("track", nogil_fn(&RTCRtpSender::GetTrack))
        .def_property_readonly("transport", nogil_fn(&RTCRtpSender::GetTransport))
        .def_property_readonly("kind", nogil_fn(&RTCRtpSender::GetKind))
        .def_property_readonly("dtmf", nogil_fn(&RTCRtpSender::GetDtmf))
        .def("getParameters", &RTCRtpSender::GetParameters, nogil())
        .def("setParameters", &RTCRtpSender::SetParameters, nogil(), pybind11::arg("mailbox"), pybind11::arg("token"),
             pybind11::arg("parameters"))
        .def("replaceTrack", &RTCRtpSender::ReplaceTrack, nogil(), pybind11::arg("track"))
        .def("setStreams", &RTCRtpSender::SetStreams, nogil(), pybind11::arg("streamIds"))
        .def("getStats", &RTCRtpSender::GetStats, nogil(), pybind11::arg("mailbox"), pybind11::arg("token"))
        .def_static("getCapabilities", &RTCRtpSender::GetCapabilities, nogil(), pybind11::arg("kind"))
        .def_property_readonly("transform", nogil_fn(&RTCRtpSender::GetTransform))
        .def("_setTransform", &RTCRtpSender::SetTransform, nogil(), pybind11::arg("transform").none(true),
             "Sets the transform and returns the one it replaced.")
        .def("_transceiverStopped", &RTCRtpSender::IsTransceiverStopped, nogil())
        .def("_lastParameters", &RTCRtpSender::GetLastParameters, nogil())
        .def("_expireParameters", &RTCRtpSender::ExpireParameters, nogil(),
             pybind11::arg("transactionId") = std::nullopt)
        .def("_clearParameters", &RTCRtpSender::ClearParameters, nogil());
  }

  Registry<RTCRtpSender, webrtc::RtpSenderInterface> &RTCRtpSender::registry() {
    static ForkLocal<Registry<RTCRtpSender, webrtc::RtpSenderInterface>> registry;
    return registry.Get();
  }

  void RTCRtpSender::SetConnection(std::weak_ptr<RTCPeerConnection> connection) {
    const std::scoped_lock lock(_mutex);
    _connection = std::move(connection);
    if (_dtmf) {
      _dtmf->SetTransceiverState(TransceiverStateGetter());
    }
  }

  std::shared_ptr<RTCPeerConnection> RTCRtpSender::GetConnection() {
    const std::scoped_lock lock(_mutex);
    return _connection.lock();
  }

  std::function<TransceiverState()> RTCRtpSender::TransceiverStateGetter() {
    return [connection = _connection, weak = weak_from_this()]() {
      auto pc = connection.lock();
      auto self = weak.lock();
      return pc && self ? pc->ShownTransceiver(*self) : TransceiverState::Gone();
    };
  }

  std::optional<std::shared_ptr<MediaStreamTrack>> RTCRtpSender::GetTrack() {
    {
      const std::scoped_lock lock(_mutex);
      if (_knownTrack) {
        return *_knownTrack ? _knownTrack : std::nullopt;
      }
    }
    auto track = _sender->track();
    if (auto *relayed = dynamic_cast<RelayedVideoTrack *>(track.get())) {
      track = relayed->track();
    }
    // wrapped out of the lock: wrapping may wait for the signaling thread
    auto wrapper = MediaStreamTrack::registry().GetOrCreate(_factory, track);

    const std::scoped_lock lock(_mutex);
    if (!_knownTrack) {
      _knownTrack = std::move(wrapper);
    }
    return *_knownTrack ? _knownTrack : std::nullopt;
  }

  void RTCRtpSender::SetKnownTrack(std::shared_ptr<MediaStreamTrack> track) {
    std::optional<std::shared_ptr<MediaStreamTrack>> known(std::move(track));
    const std::scoped_lock lock(_mutex);
    std::swap(known, _knownTrack);
  }

  std::optional<std::shared_ptr<RTCDtlsTransport>> RTCRtpSender::GetTransport() {
    auto transport = _sender->dtls_transport();
    // see GetTrack
    auto wrapper = RTCDtlsTransport::registry().GetOrCreate(_factory, transport);

    std::shared_ptr<RTCDtlsTransport> previous;
    const std::scoped_lock lock(_mutex);
    if (!_transport || _transport->transport() != transport) {
      previous = std::move(_transport);
      _transport = std::move(wrapper);
    }

    if (_transport) {
      return _transport;
    }
    return {};
  }

  webrtc::MediaType RTCRtpSender::GetKind() {
    return _sender->media_type();
  }

  std::shared_ptr<RTCDTMFSender> RTCRtpSender::GetDtmf() {
    auto dtmf = _sender->GetDtmfSender();
    // see GetTrack
    auto wrapper = RTCDTMFSender::registry().GetOrCreate(_factory, dtmf);
    const std::scoped_lock lock(_mutex);
    if (wrapper && _dtmf != wrapper) {
      _dtmf = std::move(wrapper);
      _dtmf->SetTransceiverState(TransceiverStateGetter());
    }
    return dtmf ? _dtmf : nullptr;
  }

  webrtc::RtpParameters RTCRtpSender::GetParameters() {
    {
      // the same parameters until they expire
      const std::scoped_lock lock(_mutex);
      if (_lastParameters && !_lastParametersExpired) {
        return *_lastParameters;
      }
    }
    auto parameters = _sender->GetParameters();
    // the negotiated codecs this side can send (libwebrtc also lists remote codecs it doesn't know),
    // read out of the lock: it's a call to the signaling thread
    auto connection = GetConnection();
    auto negotiated = connection ? connection->NegotiatedCodecs(_sender) : std::vector<webrtc::RtpCodecParameters>();
    if (!negotiated.empty()) {
      parameters.codecs = std::move(negotiated);
    }
    const std::scoped_lock lock(_mutex);
    _lastParameters = parameters;
    _lastParametersExpired = false;
    return parameters;
  }

  std::optional<webrtc::RtpParameters> RTCRtpSender::GetLastParameters() {
    const std::scoped_lock lock(_mutex);
    return _lastParameters;
  }

  void RTCRtpSender::ExpireParameters(const std::optional<std::string> &transactionId) {
    const std::scoped_lock lock(_mutex);
    if (_lastParameters && (!transactionId || _lastParameters->transaction_id == *transactionId)) {
      _lastParametersExpired = true;
    }
  }

  void RTCRtpSender::ClearParameters() {
    const std::scoped_lock lock(_mutex);
    _lastParameters.reset();
  }

  void RTCRtpSender::SetParameters(std::shared_ptr<Mailbox> mailbox, uint64_t token,
                                   const webrtc::RtpParameters &parameters) {
    Completion completion(std::move(mailbox), token);
    {
      const std::scoped_lock lock(_mutex);
      if (!_lastParameters) {
        completion.Fail(RTCCallbackException(webrtc::RTCErrorType::INVALID_STATE,
                                             "getParameters() must be called before setParameters()"));
        return;
      }
      if (_lastParameters->transaction_id != parameters.transaction_id) {
        completion.Fail(RTCCallbackException(webrtc::RTCErrorType::INVALID_MODIFICATION,
                                             "The transactionId doesn't match the one of the last getParameters()"));
        return;
      }
    }
    // libwebrtc takes the transaction id of its own last parameters, once
    auto current = _sender->GetParameters();
    // libwebrtc aborts the process on encodings that don't match its layers (like after renegotiation)
    bool sameLayers = current.encodings.size() == parameters.encodings.size();
    for (size_t i = 0; sameLayers && i < current.encodings.size(); ++i) {
      sameLayers = current.encodings[i].rid == parameters.encodings[i].rid;
    }
    if (!sameLayers) {
      completion.Fail(RTCCallbackException(webrtc::RTCErrorType::INVALID_MODIFICATION,
                                           "The encodings of the sender changed since getParameters()"));
      return;
    }
    // the rest, like SSRCs, may have changed since getParameters
    for (size_t i = 0; i < current.encodings.size(); ++i) {
      applySettable(parameters.encodings[i], current.encodings[i]);
    }
    current.degradation_preference = parameters.degradation_preference;
    // without a media channel (e.g. after a rollback) libwebrtc drops the callback: fails as abandoned
    _sender->SetParametersAsync(current, [completion = std::move(completion)](webrtc::RTCError error) mutable {
      if (error.ok()) {
        completion.Succeed();
      } else {
        completion.Fail(RTCCallbackException(std::move(error)));
      }
    });
  }

  bool RTCRtpSender::ReplaceTrack(std::optional<std::reference_wrapper<MediaStreamTrack>> track) {
    if (!_sender->SetTrack(track ? track->get().SentTrack().get() : nullptr)) {
      return false;
    }
    SetKnownTrack(track ? track->get().shared_from_this() : nullptr);
    return true;
  }

  void RTCRtpSender::SetStreams(const std::vector<std::string> &streamIds) {
    auto connection = GetConnection();
    if (!connection || connection->IsClosed()) {
      throw RTCException(closedError("setStreams", "RTCRtpSender"));
    }
    _sender->SetStreams(streamIds);
  }

  void RTCRtpSender::GetStats(std::shared_ptr<Mailbox> mailbox, uint64_t token) {
    Completion completion(std::move(mailbox), token);
    auto connection = GetConnection();
    if (!connection) {
      completion.Fail(RTCCallbackException(closedError("getStats", "RTCRtpSender")));
      return;
    }
    connection->CollectStats(_sender, std::move(completion));
  }

  bool RTCRtpSender::IsTransceiverStopped() {
    auto connection = GetConnection();
    auto state = connection ? connection->ShownTransceiver(*this) : TransceiverState::Gone();
    return state.stopping || state.stopped;
  }

  FrameSource RTCRtpSender::TransformSource() {
    FrameSource source;
    source.sender = true;
    source.video = _sender->media_type() == webrtc::MediaType::VIDEO;
    source.generateKeyFrame = [weak = weak_from_this()](const std::vector<std::string> &rids) {
      auto self = weak.lock();
      if (!self) {
        return FrameSource::KeyFrameResult::kRequested;
      }
      auto encodings = self->_sender->GetParameters().encodings;
      for (const auto &rid : rids) {
        // a single encoding is no layer of a rid, even if it kept the rid of simulcast negotiated away
        if (encodings.size() < 2 ||
            std::ranges::none_of(encodings, [&](const auto &encoding) { return encoding.rid == rid; })) {
          return FrameSource::KeyFrameResult::kUnknownRid;
        }
      }
      // fails only for a rid, checked above
      (void)self->_sender->GenerateKeyFrame(rids);
      return FrameSource::KeyFrameResult::kRequested;
    };
    return source;
  }

  std::shared_ptr<RtpTransform> RTCRtpSender::SetTransform(const std::shared_ptr<RtpTransform> &transform) {
    return _transform.Set(
        transform, [this]() { return TransformSource(); },
        [this](const webrtc::scoped_refptr<FrameTransformerBridge> &bridge) { _sender->SetFrameTransformer(bridge); });
  }

  std::optional<webrtc::RtpCapabilities> RTCRtpSender::GetCapabilities(const std::string &kind) {
    auto type = mediaTypeOf(kind);
    if (!type) {
      return std::nullopt;
    }
    return PeerConnectionFactory::GetOrCreateDefault()->factory()->GetRtpSenderCapabilities(*type);
  }

} // namespace python_webrtc
