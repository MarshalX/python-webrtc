//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_TRACK_DEVICE_H_
#define PYTHON_WEBRTC_MEDIA_TRACK_DEVICE_H_

#include <cstdint>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <utility>

#include <api/media_stream_interface.h>
#include <rtc_base/thread_annotations.h>

#include "../utils/fork.h"

namespace python_webrtc {

  class RTCVideoTrackSource;

  // libwebrtc: a track hides its source behind a proxy, so it finds its device here
  class TrackDevice {
  public:
    enum class Kind : uint8_t { kGenerator, kCamera, kMicrophone };

    explicit TrackDevice(Kind kind, RTCVideoTrackSource *camera = nullptr) : _kind(kind), _camera(camera) {}

    static void Register(const webrtc::MediaStreamTrackInterface *track, const std::shared_ptr<TrackDevice> &device) {
      auto &registry = DevicesByTrack();
      const Key key{track, track->id()};
      const std::scoped_lock lock(registry.mutex);
      std::erase_if(registry.devices, [](const auto &entry) { return entry.second.expired(); });
      registry.devices[key] = device;
      const std::scoped_lock deviceLock(device->_mutex);
      device->_liveTracks.insert(track);
    }

    static std::shared_ptr<TrackDevice> Find(const webrtc::MediaStreamTrackInterface *track) {
      auto &registry = DevicesByTrack();
      const Key key{track, track->id()};
      const std::scoped_lock lock(registry.mutex);
      auto it = registry.devices.find(key);
      return it != registry.devices.end() ? it->second.lock() : nullptr;
    }

    [[nodiscard]] bool IsMicrophone() const { return _kind == Kind::kMicrophone; }

    void Ended(const webrtc::MediaStreamTrackInterface *track) {
      const std::scoped_lock lock(_mutex);
      _liveTracks.erase(track);
    }

    bool AnyLive() {
      const std::scoped_lock lock(_mutex);
      return !_liveTracks.empty();
    }

    void CameraDestroyed() {
      const std::scoped_lock lock(_mutex);
      _camera = nullptr;
    }

    template <typename Use>
    bool WithCamera(Use use) {
      const std::scoped_lock lock(_mutex);
      return _camera != nullptr && use(*_camera);
    }

  private:
    // libwebrtc: a loopback remote track has the id of the local one, and an address may be reused
    using Key = std::pair<const webrtc::MediaStreamTrackInterface *, std::string>;

    struct Registry {
      std::mutex mutex;
      std::map<Key, std::weak_ptr<TrackDevice>> devices RTC_GUARDED_BY(mutex);
    };

    static Registry &DevicesByTrack() {
      static ForkLocal<Registry> registry;
      return registry.Get();
    }

    const Kind _kind;
    std::mutex _mutex;
    RTCVideoTrackSource *_camera RTC_GUARDED_BY(_mutex);
    std::set<const webrtc::MediaStreamTrackInterface *> _liveTracks RTC_GUARDED_BY(_mutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_TRACK_DEVICE_H_
