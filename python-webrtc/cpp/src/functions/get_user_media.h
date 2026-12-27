//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_FUNCTIONS_GET_USER_MEDIA_H_
#define PYTHON_WEBRTC_FUNCTIONS_GET_USER_MEDIA_H_

#include <memory>

#include "../interfaces/media_stream.h"

namespace python_webrtc {

  std::shared_ptr<MediaStream> GetUserMedia(bool audio, bool video, int width, int height, double frameRate);

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_FUNCTIONS_GET_USER_MEDIA_H_
