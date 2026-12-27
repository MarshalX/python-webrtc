//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_peer_connection.h"

#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "../../utils/gil.h"

namespace python_webrtc {

  // NOLINTNEXTLINE(readability-function-size): one chain of bindings
  void RTCPeerConnection::Init(pybind11::module &m) {
    DefineBinding(
        pybind11::class_<RTCPeerConnection, Binding, std::shared_ptr<RTCPeerConnection>>(m, "RTCPeerConnection"))
        .def_property_readonly("_id", &RTCPeerConnection::Id)
        .def_property_readonly("_hasRemoteDescription", &RTCPeerConnection::HasRemoteDescription)
        .def(pybind11::init(nogil_factory(+[](const std::optional<ConfigurationInit> &configuration) {
               return RTCPeerConnection::Create(configuration);
             })),
             pybind11::arg("configuration"))
        .def("createOffer", &RTCPeerConnection::CreateOffer, nogil(), pybind11::arg("mailbox"), pybind11::arg("token"),
             pybind11::arg("iceRestart"))
        .def("createAnswer", &RTCPeerConnection::CreateAnswer, nogil(), pybind11::arg("mailbox"),
             pybind11::arg("token"))
        .def("setLocalDescription", &RTCPeerConnection::SetLocalDescription, nogil(), pybind11::arg("mailbox"),
             pybind11::arg("token"), pybind11::arg("description"))
        .def("setRemoteDescription", &RTCPeerConnection::SetRemoteDescription, nogil(), pybind11::arg("mailbox"),
             pybind11::arg("token"), pybind11::arg("description"))
        .def(
            "addIceCandidate",
            [](RTCPeerConnection &self, std::shared_ptr<Mailbox> mailbox, uint64_t token, const std::string &candidate,
               std::optional<std::string> sdpMid, std::optional<int> sdpMLineIndex,
               std::optional<std::string> usernameFragment) {
              self.AddIceCandidate(std::move(mailbox), token, candidate,
                                   {.sdpMid = std::move(sdpMid),
                                    .sdpMLineIndex = sdpMLineIndex,
                                    .usernameFragment = std::move(usernameFragment)});
            },
            nogil(), pybind11::arg("mailbox"), pybind11::arg("token"), pybind11::arg("candidate"),
            pybind11::arg("sdpMid"), pybind11::arg("sdpMLineIndex"), pybind11::arg("usernameFragment"))
        .def("addTrack",
             pybind11::overload_cast<MediaStreamTrack &, std::optional<std::reference_wrapper<MediaStream>>>(
                 &RTCPeerConnection::AddTrack),
             nogil(), pybind11::arg("track"), pybind11::arg("stream"))
        .def("addTrack",
             pybind11::overload_cast<MediaStreamTrack &, const std::vector<MediaStream *> &>(
                 &RTCPeerConnection::AddTrack),
             nogil(), pybind11::arg("track"), pybind11::arg("streams"))
        .def("removeTrack", &RTCPeerConnection::RemoveTrack, nogil(), pybind11::arg("sender"))
        .def("addTransceiver",
             pybind11::overload_cast<webrtc::MediaType,
                                     std::optional<std::reference_wrapper<webrtc::RtpTransceiverInit>> &>(
                 &RTCPeerConnection::AddTransceiver),
             nogil(), pybind11::arg("kind"), pybind11::arg("init"))
        .def("addTransceiver",
             pybind11::overload_cast<MediaStreamTrack &,
                                     std::optional<std::reference_wrapper<webrtc::RtpTransceiverInit>> &>(
                 &RTCPeerConnection::AddTransceiver),
             nogil(), pybind11::arg("track"), pybind11::arg("init"))
        .def("getTransceivers", &RTCPeerConnection::GetTransceivers, nogil())
        .def("getSenders", &RTCPeerConnection::GetSenders, nogil())
        .def("getReceivers", &RTCPeerConnection::GetReceivers, nogil())
        .def("createDataChannel", &RTCPeerConnection::CreateDataChannel, nogil(), pybind11::arg("label"),
             pybind11::arg("ordered"), pybind11::arg("maxPacketLifeTime"), pybind11::arg("maxRetransmits"),
             pybind11::arg("protocol"), pybind11::arg("negotiated"), pybind11::arg("id"), pybind11::arg("priority"))
        .def("getStats", &RTCPeerConnection::GetStats, nogil(), pybind11::arg("mailbox"), pybind11::arg("token"))
        .def("restartIce", &RTCPeerConnection::RestartIce, nogil())
        .def("getConfiguration", &RTCPeerConnection::GetConfiguration, nogil())
        .def("setConfiguration", &RTCPeerConnection::SetConfiguration, nogil(), pybind11::arg("configuration"))
        .def("close", &RTCPeerConnection::Close, nogil())
        .def_property_readonly("sctp", nogil_fn(&RTCPeerConnection::GetSctp))
        .def_property_readonly("connectionState", nogil_fn(&RTCPeerConnection::GetConnectionState))
        .def_property_readonly("signalingState", nogil_fn(&RTCPeerConnection::GetSignalingState))
        .def_property_readonly("iceConnectionState", nogil_fn(&RTCPeerConnection::GetIceConnectionState))
        .def_property_readonly("iceGatheringState", nogil_fn(&RTCPeerConnection::GetIceGatheringState))
        .def_property_readonly("localDescription", nogil_fn(&RTCPeerConnection::GetLocalDescription))
        .def_property_readonly("remoteDescription", nogil_fn(&RTCPeerConnection::GetRemoteDescription))
        .def_property_readonly("currentLocalDescription", nogil_fn(&RTCPeerConnection::GetCurrentLocalDescription))
        .def_property_readonly("currentRemoteDescription", nogil_fn(&RTCPeerConnection::GetCurrentRemoteDescription))
        .def_property_readonly("pendingLocalDescription", nogil_fn(&RTCPeerConnection::GetPendingLocalDescription))
        .def_property_readonly("pendingRemoteDescription", nogil_fn(&RTCPeerConnection::GetPendingRemoteDescription))
        .def_property_readonly("canTrickleIceCandidates", nogil_fn(&RTCPeerConnection::GetCanTrickleIceCandidates))
        .def("_shouldFireNegotiationNeededEvent", &RTCPeerConnection::ShouldFireNegotiationNeededEvent, nogil(),
             pybind11::arg("eventId"))
        .def("_surfaceSignalingState", &RTCPeerConnection::SurfaceSignalingState, nogil(), pybind11::arg("state"))
        .def("_surfaceIceConnectionState", &RTCPeerConnection::SurfaceIceConnectionState, nogil(),
             pybind11::arg("state"))
        .def("_surfaceIceGatheringState", &RTCPeerConnection::SurfaceIceGatheringState, nogil(), pybind11::arg("state"))
        .def("_surfaceConnectionState", &RTCPeerConnection::SurfaceConnectionState, nogil(), pybind11::arg("state"))
        .def("_outdateDescriptions", &RTCPeerConnection::OutdateDescriptions, nogil())
        .def("_expireParameters", &RTCPeerConnection::ExpireParameters, nogil())
        .def_static("_connectionOf", &RTCPeerConnection::ConnectionOf, nogil(), pybind11::arg("sender"))
        .def("_showDescriptionsOf", &RTCPeerConnection::ShowDescriptionsOf, nogil(),
             pybind11::arg("snapshot") = std::nullopt);
  }

} // namespace python_webrtc
