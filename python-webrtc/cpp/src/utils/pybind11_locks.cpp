//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "pybind11_locks.h"

#include <pybind11/pybind11.h>

namespace python_webrtc::pybind11_locks {

#ifdef Py_GIL_DISABLED

  namespace {

    destructor destroyClass = nullptr;
    destructor destroyInstance = nullptr;

    template <typename F>
    void ForEachLock(const F &visit) {
      auto &internals = pybind11::detail::get_internals();
      visit(internals.mutex);
      for (size_t i = 0; i <= internals.instance_shards_mask; ++i) {
        visit(internals.instance_shards[i].mutex);
      }
    }

    void TakeFromHungThreads() {
      static bool taken = false;
      if (taken || Py_IsFinalizing() == 0) {
        return;
      }
      taken = true;
      ForEachLock([](pybind11::detail::pymutex &mutex) { mutex = pybind11::detail::pymutex(); });
    }

    void DestroyClass(PyObject *type) {
      TakeFromHungThreads();
      destroyClass(type);
    }

    void DestroyInstance(PyObject *instance) {
      TakeFromHungThreads();
      destroyInstance(instance);
    }

  } // namespace

  void FreeAtExit() {
    auto &internals = pybind11::detail::get_internals();
    auto *base = reinterpret_cast<PyTypeObject *>(internals.instance_base);

    destroyClass = internals.default_metaclass->tp_dealloc;
    destroyInstance = base->tp_dealloc;
    internals.default_metaclass->tp_dealloc = &DestroyClass;
    base->tp_dealloc = &DestroyInstance;
    for (const auto &[type, _] : internals.registered_types_py) {
      if (type->tp_dealloc == destroyInstance) {
        type->tp_dealloc = &DestroyInstance;
      }
    }
  }

  void HoldForGood() {
    ForEachLock([](pybind11::detail::pymutex &mutex) { mutex.lock(); });
  }

#else

  void FreeAtExit() {}

  void HoldForGood() {}

#endif

} // namespace python_webrtc::pybind11_locks
