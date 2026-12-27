//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_COMPLETION_H_
#define PYTHON_WEBRTC_UTILS_COMPLETION_H_

#include <cstdint>
#include <functional>
#include <memory>
#include <utility>

#include <pybind11/pybind11.h>

#include "../exceptions.h"
#include "mailbox.h"

namespace python_webrtc {

  class Completion {
  public:
    Completion(std::shared_ptr<Mailbox> mailbox, uint64_t token);

    template <typename... Args>
    void Succeed(const Args &...result) const {
      Settle(false, [result...]() { return pybind11::make_tuple(result...); });
    }

    template <typename Convert>
    void SucceedWith(Convert convert) const {
      Settle(false, [convert = std::move(convert)]() { return pybind11::make_tuple(convert()); });
    }

    void Fail(RTCCallbackException error) const;

  private:
    class PendingOperation;

    void Settle(bool failed, std::function<pybind11::tuple()> args) const;

    std::shared_ptr<PendingOperation> _operation;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_COMPLETION_H_
