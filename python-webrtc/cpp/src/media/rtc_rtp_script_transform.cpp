//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_rtp_script_transform.h"

#include <span>
#include <utility>
#include <vector>

#include <pybind11/native_enum.h>
#include <pybind11/stl.h>

#include "../utils/buffer.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"

namespace python_webrtc {

  RTCRtpScriptTransform::~RTCRtpScriptTransform() = default;

  void RTCRtpScriptTransform::Init(pybind11::module &m) {
    pybind11::native_enum<KeyFrameResult>(m, "_KeyFrameResult", "enum.Enum")
        .value("requested", KeyFrameResult::kRequested)
        .value("invalid_state", KeyFrameResult::kInvalidState)
        .value("not_found", KeyFrameResult::kNotFound)
        .finalize();
    DefineBinding(
        pybind11::class_<RTCRtpScriptTransform, RtpTransform, Binding, std::shared_ptr<RTCRtpScriptTransform>>(
            m, "RTCRtpScriptTransform"))
        .def_property_readonly("_id", &RTCRtpScriptTransform::Id)
        .def(pybind11::init(nogil_factory(+[]() { return RTCRtpScriptTransform::Create(); })))
        .def("read", &RTCRtpScriptTransform::Read)
        .def("write", &RTCRtpScriptTransform::Write, pybind11::arg("frame"), pybind11::arg("data"))
        .def("_ackWakeup", &RTCRtpScriptTransform::AckWakeup, nogil())
        .def_property_readonly("associated", nogil_fn(&RTCRtpScriptTransform::IsAssociated))
        .def_property_readonly("disassociated", nogil_fn(&RTCRtpScriptTransform::IsDisassociated))
        .def_property_readonly("sourceId", nogil_fn(&RTCRtpScriptTransform::GetSourceId))
        .def_property_readonly("ofVideoSender", nogil_fn(&RTCRtpScriptTransform::IsOfVideoSender))
        .def("generateKeyFrame", &RTCRtpScriptTransform::GenerateKeyFrame, nogil(), pybind11::arg("rid"))
        .def("sendKeyFrameRequest", &RTCRtpScriptTransform::SendKeyFrameRequest, nogil());
  }

  void RTCRtpScriptTransform::Transform(std::unique_ptr<webrtc::TransformableFrameInterface> frame) {
    if (_queue.Push(std::move(frame))) {
      Emit("_ready");
    }
  }

  void RTCRtpScriptTransform::Associate(webrtc::scoped_refptr<FrameTransformerBridge> bridge) {
    const std::scoped_lock lock(_mutex);
    _lastBridge = std::move(bridge);
  }

  void RTCRtpScriptTransform::Disassociate() {
    if (_queue.End()) {
      Emit("_ready");
    }
  }

  void RTCRtpScriptTransform::AckWakeup() {
    _queue.AcknowledgeWake();
  }

  std::shared_ptr<EncodedFrame> RTCRtpScriptTransform::Read() {
    std::optional<decltype(_queue)::Popped> popped;
    uint64_t source = 0;
    {
      const gil_release release;
      popped = _queue.Pop();
      source = GetSourceId();
    }
    if (!popped) {
      return nullptr;
    }
    return EncodedFrame::Create(std::move(popped->item), source);
  }

  bool RTCRtpScriptTransform::Write(EncodedFrame &frame, std::optional<pybind11::buffer> data) {
    // cpython: a bytearray can't resize while it has a view, so the octets stay in place without the GIL
    std::optional<pybind11::buffer_info> view;
    std::span<const uint8_t> payload;
    if (data) {
      payload = BufferSpan(*data, view.emplace());
    }
    const gil_release release;
    const auto bridge = LastBridge();
    if (!bridge || IsDisassociated()) {
      return false;
    }
    // libwebrtc: it casts a frame to the kind and direction of the bridge without a check
    const bool ofAnotherSource = frame.Source() != bridge->Id();
    if (ofAnotherSource) {
      return false;
    }
    auto transformable = frame.Take();
    if (!transformable) {
      return false;
    }
    if (view) {
      transformable->SetData(payload);
    }
    bridge->Output(std::move(transformable));
    return true;
  }

  webrtc::scoped_refptr<FrameTransformerBridge> RTCRtpScriptTransform::LastBridge() {
    const std::scoped_lock lock(_mutex);
    return _lastBridge;
  }

  bool RTCRtpScriptTransform::IsAssociated() {
    return LastBridge() && !IsDisassociated();
  }

  uint64_t RTCRtpScriptTransform::GetSourceId() {
    auto bridge = LastBridge();
    return bridge ? bridge->Id() : 0;
  }

  bool RTCRtpScriptTransform::IsOfVideoSender() {
    auto bridge = LastBridge();
    return bridge && bridge->Source().sender && bridge->Source().video;
  }

  RTCRtpScriptTransform::KeyFrameResult RTCRtpScriptTransform::GenerateKeyFrame(const std::optional<std::string> &rid) {
    auto bridge = LastBridge();
    if (!bridge || !bridge->Source().sender || !bridge->Source().video || !bridge->Source().generateKeyFrame) {
      return KeyFrameResult::kInvalidState;
    }
    std::vector<std::string> rids;
    if (rid) {
      rids.push_back(*rid);
    }
    return bridge->Source().generateKeyFrame(rids) == FrameSource::KeyFrameResult::kUnknownRid
               ? KeyFrameResult::kNotFound
               : KeyFrameResult::kRequested;
  }

  bool RTCRtpScriptTransform::SendKeyFrameRequest() {
    auto bridge = LastBridge();
    if (!bridge || bridge->Source().sender || !bridge->Source().video || !bridge->Source().sendKeyFrameRequest) {
      return false;
    }
    bridge->Source().sendKeyFrameRequest();
    return true;
  }

} // namespace python_webrtc
