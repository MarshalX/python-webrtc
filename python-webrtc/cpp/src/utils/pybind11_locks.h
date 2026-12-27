//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_PYBIND11_LOCKS_H_
#define PYTHON_WEBRTC_UTILS_PYBIND11_LOCKS_H_

namespace python_webrtc::pybind11_locks {

  void FreeAtExit();

  void HoldForGood();

} // namespace python_webrtc::pybind11_locks

#endif // PYTHON_WEBRTC_UTILS_PYBIND11_LOCKS_H_
