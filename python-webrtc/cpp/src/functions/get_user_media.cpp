//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "get_user_media.h"

#include <rtc_base/crypto_random.h>

#include "../interfaces/rtc_audio_track_source.h"
#include "../interfaces/rtc_video_track_source.h"
#include "../media/track_device.h"

namespace python_webrtc {

  namespace {

    webrtc::scoped_refptr<webrtc::AudioTrackInterface>
    CreateSyntheticMicrophoneTrack(const std::shared_ptr<PeerConnectionFactory> &factory) {
      auto source = webrtc::make_ref_counted<RTCAudioTrackSource>();
      source->StartMicrophone();
      auto track = factory->factory()->CreateAudioTrack(webrtc::CreateRandomUuid(), source.get());
      TrackDevice::Register(track.get(), source->device());
      return track;
    }

    webrtc::scoped_refptr<webrtc::VideoTrackInterface>
    CreateSyntheticCameraTrack(const std::shared_ptr<PeerConnectionFactory> &factory, int width, int height,
                               double frameRate) {
      auto source = webrtc::make_ref_counted<RTCVideoTrackSource>(false, std::nullopt);
      source->StartCamera(width, height, frameRate);
      auto track = factory->factory()->CreateVideoTrack(source, webrtc::CreateRandomUuid());
      TrackDevice::Register(track.get(), source->device());
      return track;
    }

  } // namespace

  std::shared_ptr<MediaStream> GetUserMedia(bool audio, bool video, int width, int height, double frameRate) {
    auto factory = PeerConnectionFactory::GetOrCreateDefault();
    auto stream = factory->factory()->CreateLocalMediaStream(webrtc::CreateRandomUuid());

    if (audio) {
      stream->AddTrack(CreateSyntheticMicrophoneTrack(factory));
    }

    if (video) {
      stream->AddTrack(CreateSyntheticCameraTrack(factory, width, height, frameRate));
    }

    return MediaStream::registry().GetOrCreate(factory, stream);
  }

} // namespace python_webrtc
