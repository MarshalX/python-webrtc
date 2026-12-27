//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_RTC_RTP_SCRIPT_TRANSFORM_H_
#define PYTHON_WEBRTC_MEDIA_RTC_RTP_SCRIPT_TRANSFORM_H_

#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <string>

#include <api/frame_transformer_interface.h>
#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

#include "../utils/binding.h"
#include "../utils/native_object.h"
#include "../utils/waking_queue.h"
#include "encoded_frame.h"
#include "frame_transformer_bridge.h"

namespace python_webrtc {

  class RTCRtpScriptTransform : public RtpTransform,
                                public NativeObject<RTCRtpScriptTransform>,
                                public Emitter<RTCRtpScriptTransform> {
  public:
    static constexpr const char *kName = "RTCRtpScriptTransform";
    static constexpr size_t kMaxQueuedFrames = 60;

    enum class KeyFrameResult : uint8_t { kRequested, kInvalidState, kNotFound };

    ~RTCRtpScriptTransform() override;

    RTCRtpScriptTransform(const RTCRtpScriptTransform &) = delete;
    RTCRtpScriptTransform &operator=(const RTCRtpScriptTransform &) = delete;

    static void Init(pybind11::module &m);

    void Transform(std::unique_ptr<webrtc::TransformableFrameInterface> frame) override;

    void Associate(webrtc::scoped_refptr<FrameTransformerBridge> bridge) override;

    void Disassociate() override;

    std::shared_ptr<EncodedFrame> Read();

    bool Write(EncodedFrame &frame, std::optional<pybind11::buffer> data);

    void AckWakeup();

    bool IsAssociated();

    bool IsDisassociated() const { return _queue.Ended(); }

    uint64_t GetSourceId();

    bool IsOfVideoSender();

    KeyFrameResult GenerateKeyFrame(const std::optional<std::string> &rid);

    bool SendKeyFrameRequest();

  private:
    friend class NativeObject<RTCRtpScriptTransform>;

    RTCRtpScriptTransform() = default;

    webrtc::scoped_refptr<FrameTransformerBridge> LastBridge();

    std::mutex _mutex;
    webrtc::scoped_refptr<FrameTransformerBridge> _lastBridge RTC_GUARDED_BY(_mutex);
    WakingQueue<std::unique_ptr<webrtc::TransformableFrameInterface>> _queue{kMaxQueuedFrames};
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_RTC_RTP_SCRIPT_TRANSFORM_H_
