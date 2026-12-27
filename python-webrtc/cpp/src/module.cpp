//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include <pybind11/pybind11.h>

#include "codecs/openh264.h"
#include "exceptions.h"
#include "functions/functions.h"
#include "interfaces/interfaces.h"
#include "media/media.h"
#include "models/models.h"
#include "testing.h"
#include "utils/binding.h"
#include "utils/dispatcher.h"
#include "utils/libwebrtc_thread.h"
#include "utils/mailbox.h"
#include "utils/pybind11_locks.h"

namespace py = pybind11;

PYBIND11_MODULE(wrtc, m, pybind11::mod_gil_not_used()) {
  py::module_::import("atexit").attr("register")(py::cpp_function(&python_webrtc::Dispatcher::StopAtExit));
  // os: ASan's quarantine and TSan's shadow memory hide leaks from the resident memory
#ifdef WRTC_SANITIZED
  m.attr("_sanitized") = true;
#else
  m.attr("_sanitized") = false;
#endif
  // os: TSan ends a forked child that starts a thread
#ifdef WRTC_THREAD_SANITIZED
  m.attr("_thread_sanitized") = true;
#else
  m.attr("_thread_sanitized") = false;
#endif

  python_webrtc::Exceptions::Init(m);
  python_webrtc::Dispatcher::Init(m);
  python_webrtc::Mailbox::Init(m);
  python_webrtc::Binding::Init(m);
  python_webrtc::Models::Init(m);
  python_webrtc::Interfaces::Init(m);
  python_webrtc::Functions::Init(m);
  python_webrtc::bindFrames(m);
  python_webrtc::Interfaces::InitFrameReadersAndWriters(m);
  python_webrtc::bindTransforms(m);
  python_webrtc::OpenH264::Init(m);
  python_webrtc::Testing::Init(m);
  python_webrtc::pybind11_locks::FreeAtExit();
}
