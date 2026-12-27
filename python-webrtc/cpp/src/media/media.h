//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_MEDIA_H_
#define PYTHON_WEBRTC_MEDIA_MEDIA_H_

#include <pybind11/pybind11.h>

namespace python_webrtc {

  void bindFrames(pybind11::module &m);

  void bindTransforms(pybind11::module &m);

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_MEDIA_H_
