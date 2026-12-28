//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_CODECS_PIXEL_BUFFER_PLANES_H_
#define PYTHON_WEBRTC_CODECS_PIXEL_BUFFER_PLANES_H_

#ifdef __APPLE__

#include <cstddef>
#include <cstdint>

#include <CoreVideo/CoreVideo.h>

namespace python_webrtc {

  inline uint8_t *PlaneData(CVPixelBufferRef pixelBuffer, size_t plane) {
    return static_cast<uint8_t *>(CVPixelBufferGetBaseAddressOfPlane(pixelBuffer, plane));
  }

  inline int PlaneStride(CVPixelBufferRef pixelBuffer, size_t plane) {
    return static_cast<int>(CVPixelBufferGetBytesPerRowOfPlane(pixelBuffer, plane));
  }

} // namespace python_webrtc

#endif

#endif // PYTHON_WEBRTC_CODECS_PIXEL_BUFFER_PLANES_H_
