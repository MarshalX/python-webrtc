//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_TESTING_H_
#define PYTHON_WEBRTC_TESTING_H_

#include <pybind11/pybind11.h>

#include <cstdint>
#include <string>

namespace python_webrtc {

  class RTCPeerConnection;

  class Testing {
  public:
    static void Init(pybind11::module &m);

  private:
    static void AnnounceDataChannel(RTCPeerConnection &connection, const std::string &label, uint16_t priority);

    static void BindDataChannels(pybind11::module &testing);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_TESTING_H_
