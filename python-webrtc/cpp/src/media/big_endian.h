//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_BIG_ENDIAN_H_
#define PYTHON_WEBRTC_MEDIA_BIG_ENDIAN_H_

#include <cstddef>
#include <cstdint>
#include <vector>

namespace python_webrtc {

  inline constexpr int kBitsPerByte = 8;

  // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): a value and its size
  inline void AppendBigEndian(std::vector<uint8_t> &out, uint64_t value, size_t size) {
    for (size_t i = size; i > 0; --i) {
      out.push_back(static_cast<uint8_t>(value >> (kBitsPerByte * (i - 1))));
    }
  }

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_BIG_ENDIAN_H_
