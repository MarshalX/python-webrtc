//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_LOCAL_AUDIO_SINK_H_
#define PYTHON_WEBRTC_MEDIA_LOCAL_AUDIO_SINK_H_

#include <api/media_stream_interface.h>

namespace python_webrtc {

  class LocalAudioSink : public webrtc::AudioTrackSinkInterface {
  public:
    // libwebrtc: its own sinks answer a channel count, or -1 if unknown
    [[nodiscard]] int NumPreferredChannels() const final { return kChannelsOfTheSource; }

    static bool Is(const webrtc::AudioTrackSinkInterface &sink) {
      return sink.NumPreferredChannels() == kChannelsOfTheSource;
    }

  private:
    static constexpr int kChannelsOfTheSource = 0;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_LOCAL_AUDIO_SINK_H_
