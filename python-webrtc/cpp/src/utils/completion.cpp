//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "completion.h"

namespace python_webrtc {

  class Completion::PendingOperation {
  public:
    PendingOperation(std::shared_ptr<Mailbox> mailbox, uint64_t token) : _mailbox(std::move(mailbox)), _token(token) {}

    ~PendingOperation() {
      const bool abandoned = _mailbox != nullptr;
      if (abandoned) {
        Fail(RTCCallbackException(webrtc::RTCErrorType::INVALID_STATE, "The operation was abandoned"));
      }
    }

    PendingOperation(const PendingOperation &) = delete;
    PendingOperation &operator=(const PendingOperation &) = delete;

    void Fail(RTCCallbackException error) {
      Settle(true, [error = std::move(error)]() { return pybind11::make_tuple(error.ToPython()); });
    }

    void Settle(bool failed, std::function<pybind11::tuple()> args) {
      if (auto mailbox = std::exchange(_mailbox, nullptr)) {
        mailbox->Post(Record{.token = _token, .failed = failed, .args = std::move(args)});
      }
    }

  private:
    std::shared_ptr<Mailbox> _mailbox;
    const uint64_t _token;
  };

  Completion::Completion(std::shared_ptr<Mailbox> mailbox, uint64_t token)
      : _operation(std::make_shared<PendingOperation>(std::move(mailbox), token)) {}

  void Completion::Fail(RTCCallbackException error) const {
    _operation->Fail(std::move(error));
  }

  void Completion::Settle(bool failed, std::function<pybind11::tuple()> args) const {
    _operation->Settle(failed, std::move(args));
  }

} // namespace python_webrtc
