//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_SFRAME_TRANSFORM_H_
#define PYTHON_WEBRTC_MEDIA_SFRAME_TRANSFORM_H_

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <tuple>
#include <utility>

#include <api/frame_transformer_interface.h>
#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

#include "../enums/enums.h"
#include "../utils/binding.h"
#include "../utils/native_object.h"
#include "frame_transformer_bridge.h"
#include "sframe.h"

namespace python_webrtc {

  template <>
  struct StrEnum<SFrameError> {
    static constexpr auto name = pybind11::detail::const_name("SFrameTransformErrorEventType");
    static constexpr auto values = std::to_array<std::pair<SFrameError, const char *>>({
        {SFrameError::kAuthentication, "authentication"},
        {SFrameError::kKeyId, "keyID"},
        {SFrameError::kSyntax, "syntax"},
    });
  };

  class SFrameTransform : public RtpTransform, public NativeObject<SFrameTransform>, public Emitter<SFrameTransform> {
  public:
    static constexpr const char *kName = "SFrameTransform";

    static std::shared_ptr<SFrameTransform> Create(int cipherSuite, bool encrypting);

    ~SFrameTransform() override;

    SFrameTransform(const SFrameTransform &) = delete;
    SFrameTransform &operator=(const SFrameTransform &) = delete;

    static void Init(pybind11::module &m);

    void Transform(std::unique_ptr<webrtc::TransformableFrameInterface> frame) override;

    void Associate(webrtc::scoped_refptr<FrameTransformerBridge> bridge) override;

    void Disassociate() override;

    [[nodiscard]] bool IsEncrypting() const { return _encrypting; }

    bool IsAssociated();

    SFrameContext &Context() { return _context; }

    pybind11::object Encrypt(const pybind11::buffer &data);

    using PlaintextOrNone = pybind11::object;
    using ErrorOrNone = std::optional<SFrameError>;
    using KeyId = std::optional<uint64_t>;

    std::tuple<PlaintextOrNone, ErrorOrNone, KeyId> Decrypt(const pybind11::buffer &data);

  private:
    friend class NativeObject<SFrameTransform>;

    SFrameTransform(SFrameCipherSuite suite, bool encrypting);

    void ReportError(SFrameError error, std::optional<uint64_t> keyId,
                     std::unique_ptr<webrtc::TransformableFrameInterface> frame, uint64_t source);

    const bool _encrypting;
    SFrameContext _context;

    const std::shared_ptr<std::atomic<size_t>> _queuedErrors = std::make_shared<std::atomic<size_t>>(0);

    std::mutex _mutex;
    webrtc::scoped_refptr<FrameTransformerBridge> _bridge RTC_GUARDED_BY(_mutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_SFRAME_TRANSFORM_H_
