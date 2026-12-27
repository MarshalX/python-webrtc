//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "binding.h"

#include "gil.h"

namespace python_webrtc {

  bool Binding::Bind(std::shared_ptr<Mailbox> mailbox) {
    if (!mailbox) {
      return false;
    }
    const std::scoped_lock lock(_mutex);
    if (_mailbox && !_mailbox->Closed()) {
      return false;
    }
    _mailbox = std::move(mailbox);
    return true;
  }

  void Binding::Inherit(const Binding &parent) {
    (void)Bind(parent.mailbox());
  }

  Binding::UnboundMailboxId Binding::Unbind() {
    std::shared_ptr<Mailbox> unbound;
    {
      const std::scoped_lock lock(_mutex);
      unbound.swap(_mailbox);
    }
    return unbound ? std::optional(unbound->Id()) : std::nullopt;
  }

  bool Binding::IsBound() const {
    const std::scoped_lock lock(_mutex);
    return _mailbox && !_mailbox->Closed();
  }

  void Binding::Post(Record record) const {
    if (auto bound = mailbox()) {
      bound->Post(std::move(record));
    }
  }

  std::shared_ptr<Mailbox> Binding::mailbox() const {
    const std::scoped_lock lock(_mutex);
    return _mailbox;
  }

  std::optional<uint64_t> Binding::MailboxId() const {
    auto bound = mailbox();
    if (!bound || bound->Closed()) {
      return std::nullopt;
    }
    return bound->Id();
  }

  void Binding::Init(pybind11::module &m) {
    pybind11::class_<Binding, std::shared_ptr<Binding>>(m, "Binding");
  }

} // namespace python_webrtc
