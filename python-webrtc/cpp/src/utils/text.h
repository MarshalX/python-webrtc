//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_TEXT_H_
#define PYTHON_WEBRTC_UTILS_TEXT_H_

#include <string_view>

#include <pybind11/pybind11.h>

namespace python_webrtc {

  // Text that may come from the remote peer, which libwebrtc doesn't validate: what isn't UTF-8 becomes U+FFFD
  inline pybind11::object DecodeUtf8(std::string_view text) {
    auto decoded = pybind11::reinterpret_steal<pybind11::object>(
        PyUnicode_DecodeUTF8(text.data(), static_cast<Py_ssize_t>(text.size()), "replace"));
    if (!decoded) {
      throw pybind11::error_already_set();
    }
    return decoded;
  }

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_TEXT_H_
