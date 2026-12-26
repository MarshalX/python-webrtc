//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include <pybind11/pybind11.h>

#if defined(__linux__) && PY_VERSION_HEX < 0x030E0000

#include <unistd.h>
#include <unwind.h>

namespace {

  bool PythonIsFinalizing() {
#if PY_VERSION_HEX >= 0x030D0000
    return Py_IsFinalizing() != 0;
#else
    return _Py_IsFinalizing() != 0;
#endif
  }

  [[noreturn]] void HangThread() {
    while (true) {
      (void)::pause();
    }
  }

} // namespace

// NOLINTBEGIN(bugprone-reserved-identifier,cert-dcl37-c,cert-dcl51-cpp,bugprone-easily-swappable-parameters)
extern "C" {

_Unwind_Reason_Code __real___gxx_personality_v0(int version, _Unwind_Action actions,
                                                _Unwind_Exception_Class exceptionClass, _Unwind_Exception *exception,
                                                _Unwind_Context *context);

// the linker sends every C++ frame of the extension here (--wrap): Python ends a thread at exit by unwinding it
__attribute__((visibility("hidden"))) _Unwind_Reason_Code
__wrap___gxx_personality_v0(int version, _Unwind_Action actions, _Unwind_Exception_Class exceptionClass,
                            _Unwind_Exception *exception, _Unwind_Context *context) {
  const bool forced = (actions & _UA_FORCE_UNWIND) != 0;
  if (forced && PythonIsFinalizing()) {
    HangThread();
  }
  return __real___gxx_personality_v0(version, actions, exceptionClass, exception, context);
}
}
// NOLINTEND(bugprone-reserved-identifier,cert-dcl37-c,cert-dcl51-cpp,bugprone-easily-swappable-parameters)

#endif
