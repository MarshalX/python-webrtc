//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_FORK_H_
#define PYTHON_WEBRTC_UTILS_FORK_H_

#include <atomic>

namespace python_webrtc {

  inline std::atomic<int> &Forks() {
    static std::atomic<int> forks{0};
    return forks;
  }

  template <typename T>
  class ForkLocal {
  public:
    T &Get() {
      Holder *holder = _holder.load(std::memory_order_acquire);
      const int forks = Forks().load();
      if (holder == nullptr || holder->generation != forks) {
        auto *fresh = new Holder{forks};
        if (_holder.compare_exchange_strong(holder, fresh)) {
          holder = fresh;
        } else {
          delete fresh;
        }
      }
      return holder->instance;
    }

  private:
    struct Holder {
      int generation;
      T instance;
    };

    std::atomic<Holder *> _holder{nullptr};
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_FORK_H_
