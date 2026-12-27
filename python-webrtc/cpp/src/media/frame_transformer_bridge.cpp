//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "frame_transformer_bridge.h"

#include <utility>

#include <api/make_ref_counted.h>

#include "../exceptions.h"
#include "../utils/libwebrtc_thread.h"

namespace python_webrtc {

  void RtpTransform::Init(pybind11::module &m) {
    pybind11::class_<RtpTransform, std::shared_ptr<RtpTransform>>(m, "_RtpTransform");
  }

  namespace {

    uint64_t NextBridgeId() {
      static std::atomic<uint64_t> last{0};
      return ++last;
    }

  } // namespace

  FrameTransformerBridge::FrameTransformerBridge(FrameSource source) : _source(std::move(source)), _id(NextBridgeId()) {
    _counter.alive++;
  }

  FrameTransformerBridge::~FrameTransformerBridge() {
    // race: on a libwebrtc thread, where a transform whose last reference this is goes to the Dispatcher to die
    _transform.reset();
    _counter.alive--;
  }

  void FrameTransformerBridge::SetTransform(std::shared_ptr<RtpTransform> transform) {
    // race: declared before the lock, so that it is released out of it
    std::shared_ptr<RtpTransform> previous;
    const std::scoped_lock lock(_mutex);
    previous = std::exchange(_transform, std::move(transform));
  }

  void FrameTransformerBridge::Transform(std::unique_ptr<webrtc::TransformableFrameInterface> frame) {
    TagNativeThread();
    std::shared_ptr<RtpTransform> transform;
    {
      const std::scoped_lock lock(_mutex);
      transform = _transform;
    }
    if (transform) {
      transform->Transform(std::move(frame));
    } else {
      Output(std::move(frame));
    }
  }

  void FrameTransformerBridge::Output(std::unique_ptr<webrtc::TransformableFrameInterface> frame) {
    // race: called under the lock, so that none is called once unregistered, when the queue it posts to may be gone
    const std::scoped_lock lock(_mutex);
    auto it = _callbackBySsrc.find(frame->GetSsrc());
    const auto &callback = it != _callbackBySsrc.end() ? it->second : _callback;
    if (callback) {
      callback->OnTransformedFrame(std::move(frame));
    }
  }

  void FrameTransformerBridge::RegisterTransformedFrameCallback(
      webrtc::scoped_refptr<webrtc::TransformedFrameCallback> callback) {
    const std::scoped_lock lock(_mutex);
    _callback = std::move(callback);
  }

  void FrameTransformerBridge::RegisterTransformedFrameSinkCallback(
      webrtc::scoped_refptr<webrtc::TransformedFrameCallback> callback, uint32_t ssrc) {
    const std::scoped_lock lock(_mutex);
    _callbackBySsrc[ssrc] = std::move(callback);
  }

  void FrameTransformerBridge::UnregisterTransformedFrameCallback() {
    webrtc::scoped_refptr<webrtc::TransformedFrameCallback> previous;
    const std::scoped_lock lock(_mutex);
    previous = std::move(_callback);
  }

  void FrameTransformerBridge::UnregisterTransformedFrameSinkCallback(uint32_t ssrc) {
    webrtc::scoped_refptr<webrtc::TransformedFrameCallback> previous;
    const std::scoped_lock lock(_mutex);
    auto it = _callbackBySsrc.find(ssrc);
    if (it != _callbackBySsrc.end()) {
      previous = std::move(it->second);
      _callbackBySsrc.erase(it);
    }
  }

  std::shared_ptr<RtpTransform> TransformSlot::Get() {
    const std::scoped_lock lock(_mutex);
    return _transform;
  }

  TransformSlot::ReplacedTransform
  TransformSlot::Set(const std::shared_ptr<RtpTransform> &transform, const std::function<FrameSource()> &source,
                     const std::function<void(const webrtc::scoped_refptr<FrameTransformerBridge> &)> &install) {
    const std::scoped_lock setLock(_setMutex);
    const bool alreadySet = transform && transform == Get();
    if (alreadySet) {
      return nullptr;
    }
    if (transform && !transform->TakeOwnership()) {
      throw RTCException(webrtc::RTCErrorType::INVALID_STATE,
                         "The transform is already used by an RTCRtpSender or RTCRtpReceiver");
    }
    webrtc::scoped_refptr<FrameTransformerBridge> bridge;
    std::shared_ptr<RtpTransform> previous;
    bool installing = false;
    {
      const std::scoped_lock lock(_mutex);
      if (!_bridge && transform) {
        _bridge = webrtc::make_ref_counted<FrameTransformerBridge>(source());
        installing = true;
      }
      bridge = _bridge;
      previous = std::exchange(_transform, transform);
    }
    if (transform) {
      transform->Associate(bridge);
    }
    if (bridge) {
      bridge->SetTransform(transform);
    }
    if (previous) {
      previous->Disassociate();
    }
    // race: installed after the transform is set, as frames may come right away
    if (installing) {
      install(bridge);
    }
    return previous;
  }

  void TransformSlot::Release() {
    const std::scoped_lock setLock(_setMutex);
    std::shared_ptr<RtpTransform> transform;
    webrtc::scoped_refptr<FrameTransformerBridge> bridge;
    {
      const std::scoped_lock lock(_mutex);
      transform = _transform;
      bridge = _bridge;
    }
    if (bridge) {
      bridge->SetTransform(nullptr);
    }
    if (transform) {
      transform->Disassociate();
    }
  }

} // namespace python_webrtc
