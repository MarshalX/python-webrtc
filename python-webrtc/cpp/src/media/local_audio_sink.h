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

  // A sink of ours on a track (a processor, a monitor): it takes the audio of the source as it is, while a sender's
  // gets only what libwebrtc can encode
  class LocalAudioSink : public webrtc::AudioTrackSinkInterface {
  public:
    // what a libwebrtc sink never answers: a channel count, or -1 if unknown
    [[nodiscard]] int NumPreferredChannels() const final { return kAsTheyAre; }

    static bool Is(const webrtc::AudioTrackSinkInterface &sink) { return sink.NumPreferredChannels() == kAsTheyAre; }

  private:
    static constexpr int kAsTheyAre = 0;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_LOCAL_AUDIO_SINK_H_
