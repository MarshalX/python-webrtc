//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "encoded_frame.h"

#include <cmath>
#include <string>
#include <utility>
#include <variant>
#include <vector>

#include <api/video/video_frame_metadata.h>
#include <rtc_base/time_utils.h>

#include <pybind11/stl.h>

#include "../utils/buffer.h"
#include "../utils/gil.h"

namespace python_webrtc {

  namespace {

    constexpr double kUsPerMs = 1000;

    double UnixMsOfMonotonic(webrtc::Timestamp monotonic) {
      return (static_cast<double>(monotonic.us()) / kUsPerMs) +
             static_cast<double>(webrtc::TimeUTCMillis() - webrtc::TimeMillis());
    }

    using Value = std::variant<bool, int64_t, double, std::string, std::vector<int64_t>>;

    struct Metadata {
      std::vector<std::pair<const char *, Value>> entries;

      void Set(const char *name, Value value) { entries.emplace_back(name, std::move(value)); }
    };

    std::vector<int64_t> Integers(auto &&values) {
      return {values.begin(), values.end()};
    }

    void SetVideoMetadata(Metadata &metadata, const webrtc::TransformableVideoFrameInterface &video) {
      const auto videoMetadata = video.Metadata();
      metadata.Set("contributingSources", Integers(videoMetadata.GetCsrcs()));
      if (auto frameId = videoMetadata.GetFrameId()) {
        metadata.Set("frameId", *frameId);
      }
      if (auto dependencies = videoMetadata.GetDependencies()) {
        metadata.Set("dependencies", Integers(*dependencies));
      }
      metadata.Set("width", static_cast<int64_t>(videoMetadata.GetWidth()));
      metadata.Set("height", static_cast<int64_t>(videoMetadata.GetHeight()));
      metadata.Set("spatialIndex", static_cast<int64_t>(videoMetadata.GetSpatialIndex()));
      metadata.Set("temporalIndex", static_cast<int64_t>(videoMetadata.GetTemporalIndex()));
      if (auto timestamp = video.GetPresentationTimestamp()) {
        metadata.Set("timestamp", timestamp->us());
      }
      metadata.Set("keyFrame", video.IsKeyFrame());
      if (auto rid = video.Rid()) {
        metadata.Set("rid", *rid);
      }
    }

    double LinearAudioLevel(uint8_t minusDbov) {
      constexpr double base = 10;
      constexpr double dbPerDecade = 20;
      constexpr uint8_t silence = 127;
      return minusDbov >= silence ? 0.0 : std::pow(base, -static_cast<double>(minusDbov) / dbPerDecade);
    }

    void SetAudioMetadata(Metadata &metadata, const webrtc::TransformableAudioFrameInterface &audio) {
      metadata.Set("contributingSources", Integers(audio.GetContributingSources()));
      if (auto sequenceNumber = audio.SequenceNumber()) {
        metadata.Set("sequenceNumber", static_cast<int64_t>(*sequenceNumber));
      }
      if (auto level = audio.AudioLevel()) {
        metadata.Set("audioLevel", LinearAudioLevel(*level));
      }
    }

    Metadata MetadataOf(const webrtc::TransformableFrameInterface &frame) {
      Metadata metadata;
      metadata.Set("synchronizationSource", static_cast<int64_t>(frame.GetSsrc()));
      metadata.Set("payloadType", static_cast<int64_t>(frame.GetPayloadType()));
      metadata.Set("rtpTimestamp", static_cast<int64_t>(std::visit([](auto timestamp) { return timestamp.value; },
                                                                   frame.GetRtpTimestampInfo())));
      if (auto time = frame.ReceiveTime()) {
        metadata.Set("receiveTime", UnixMsOfMonotonic(*time));
      }
      if (auto time = frame.CaptureTime()) {
        // libwebrtc: a received frame has the capture time of the remote clock, since the NTP epoch (1900)
        const bool received = frame.GetDirection() == webrtc::TransformableFrameInterface::Direction::kReceiver;
        const auto ntpEpochMs = static_cast<double>(webrtc::kNtpJan1970Millisecs);
        const double remoteUnixMs = (static_cast<double>(time->us()) / kUsPerMs) - ntpEpochMs;
        metadata.Set("captureTime", received ? remoteUnixMs : UnixMsOfMonotonic(*time));
      }
      if (auto offset = frame.SenderCaptureTimeOffset()) {
        metadata.Set("senderCaptureTimeOffset", offset->ms<double>());
      }
      metadata.Set("mimeType", frame.GetMimeType());

      if (const auto *video = dynamic_cast<const webrtc::TransformableVideoFrameInterface *>(&frame)) {
        SetVideoMetadata(metadata, *video);
      } else if (const auto *audio = dynamic_cast<const webrtc::TransformableAudioFrameInterface *>(&frame)) {
        SetAudioMetadata(metadata, *audio);
      }
      return metadata;
    }

  } // namespace

  EncodedFrame::EncodedFrame(std::unique_ptr<webrtc::TransformableFrameInterface> frame, uint64_t source)
      : _video(dynamic_cast<webrtc::TransformableVideoFrameInterface *>(frame.get()) != nullptr), _source(source),
        _frame(std::move(frame)) {}

  void EncodedFrame::Init(pybind11::module &m) {
    pybind11::class_<EncodedFrame, std::shared_ptr<EncodedFrame>>(m, "RTCEncodedFrame")
        .def_property_readonly("_id", &EncodedFrame::Id)
        .def_property_readonly("video", &EncodedFrame::IsVideo)
        .def("getData", &EncodedFrame::GetData)
        .def("getMetadata", &EncodedFrame::GetMetadata);
  }

  pybind11::bytearray EncodedFrame::GetData() {
    // race: the lock is taken with the GIL held, as its holders never wait for the GIL
    const std::scoped_lock lock(_mutex);
    return _frame ? ByteArray(_frame->GetData()) : pybind11::bytearray();
  }

  pybind11::dict EncodedFrame::GetMetadata() {
    Metadata metadata;
    {
      const std::scoped_lock lock(_mutex);
      if (_frame) {
        metadata = MetadataOf(*_frame);
      }
    }
    pybind11::dict dict;
    for (const auto &[name, value] : metadata.entries) {
      dict[name] = pybind11::cast(value);
    }
    return dict;
  }

  std::unique_ptr<webrtc::TransformableFrameInterface> EncodedFrame::Take() {
    const std::scoped_lock lock(_mutex);
    return std::move(_frame);
  }

} // namespace python_webrtc
