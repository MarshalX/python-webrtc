//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_BINDING_H_
#define PYTHON_WEBRTC_UTILS_BINDING_H_

#include <cstdint>
#include <memory>
#include <mutex>
#include <optional>
#include <utility>

#include <pybind11/pybind11.h>
#include <rtc_base/thread_annotations.h>

#include "libwebrtc_thread.h"
#include "mailbox.h"

namespace python_webrtc {

  class Binding {
  public:
    bool Bind(std::shared_ptr<Mailbox> mailbox);

    void Inherit(const Binding &parent);

    using UnboundMailboxId = std::optional<uint64_t>;

    UnboundMailboxId Unbind();

    [[nodiscard]] bool IsBound() const;

    void Post(Record record) const;

    [[nodiscard]] std::shared_ptr<Mailbox> mailbox() const;

    [[nodiscard]] std::optional<uint64_t> MailboxId() const;

    static void Init(pybind11::module &m);

  private:
    mutable std::mutex _mutex;
    std::shared_ptr<Mailbox> _mailbox RTC_GUARDED_BY(_mutex);
  };

  template <typename Class>
  Class DefineBinding(Class cls) {
    using T = Class::type;
    cls.def(
           "_bind", [](T &self, std::shared_ptr<Mailbox> mailbox) { return self.Bind(std::move(mailbox)); },
           pybind11::arg("mailbox"))
        .def_property_readonly("_bound", [](const T &self) { return self.IsBound(); })
        .def_property_readonly("_mailbox", [](const T &self) { return self.MailboxId(); });
    return cls;
  }

  template <typename T>
  class Emitter : public Binding {
  protected:
    template <typename... Args>
    void Emit(const char *name, Args &&...args) {
      auto self = Source();
      if (!self) {
        return;
      }
      Post(Record{.source = self,
                  .target = self->Id(),
                  .name = name,
                  // NOLINTNEXTLINE(clang-analyzer-cplusplus.NewDeleteLeaks): the analyzer loses a moved shared_ptr
                  .args = [self, ... args = std::forward<Args>(args)]() mutable {
                    return pybind11::make_tuple(self, std::move(args)...);
                  }});
    }

    template <typename Convert>
    void EmitConverted(const char *name, Convert convert) {
      auto self = Source();
      if (!self) {
        return;
      }
      Post(Record{.source = self,
                  .target = self->Id(),
                  .name = name,
                  // NOLINTNEXTLINE(clang-analyzer-cplusplus.NewDeleteLeaks): the analyzer loses a moved shared_ptr
                  .args = [self, convert = std::move(convert)]() { return pybind11::make_tuple(self, convert()); }});
    }

  private:
    std::shared_ptr<T> Source() {
      CheckNativeThreadDetached("Emitter::Emit");
      if (!IsBound()) {
        return nullptr;
      }
      auto nullWhileConstructing = static_cast<T *>(this)->weak_from_this().lock();
      return nullWhileConstructing;
    }

    friend T;

    Emitter() = default;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_BINDING_H_
