//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_DESCRIPTION_VIEWS_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_DESCRIPTION_VIEWS_H_

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <utility>
#include <vector>

#include <api/jsep.h>
#include <rtc_base/thread_annotations.h>

#include "../../models/python_webrtc/rtc_session_description.h"
#include "../rtc_rtp_sender.h"
#include "../transceiver_state.h"

namespace python_webrtc {

  enum class DescriptionKind : uint8_t {
    kLocal,
    kRemote,
    kCurrentLocal,
    kCurrentRemote,
    kPendingLocal,
    kPendingRemote
  };

  class DescriptionViews {
  public:
    static constexpr size_t kKinds = 6;

    struct View {
      const webrtc::SessionDescriptionInterface *description = nullptr;
      std::optional<RTCSessionDescriptionInit> init;
    };

    struct TransceiverView {
      std::shared_ptr<RTCRtpSender> sender;
      TransceiverState state;
    };

    using LiveDescriptions = std::vector<const webrtc::SessionDescriptionInterface *>;

    struct Read {
      View view;
      LiveDescriptions live;
    };

    struct Snapshot {
      std::array<View, kKinds> kinds;
      LiveDescriptions live;
      std::vector<TransceiverView> transceivers;

      View &Of(DescriptionKind kind) { return kinds[static_cast<size_t>(kind)]; }
    };

    struct Found {
      std::optional<Read> read;
      bool shown = false;
      uint64_t generation = 0;
    };

    [[nodiscard]] Found Find(DescriptionKind kind, std::optional<uint64_t> mailbox) const;

    struct CachedRead {
      std::optional<uint64_t> mailbox;
      uint64_t generation = 0;
      Read read;
    };

    void Cache(DescriptionKind kind, CachedRead read);

    std::shared_ptr<RTCSessionDescription> WrapperOf(DescriptionKind kind, const Read &current,
                                                     bool replaceIfSdpChanged);

    uint64_t Keep(Snapshot snapshot);

    void SetCompletedOperation(uint64_t snapshot) { _completedOperationSnapshot = snapshot; }

    void Show(std::optional<uint64_t> eventSnapshot);

    void ShowLiveState();

    void Outdate();

    struct ShownTransceiver {
      bool showsSnapshot = false;
      std::optional<TransceiverState> state;
    };

    [[nodiscard]] ShownTransceiver TransceiverOf(const RTCRtpSender &sender) const;

    void ChangeTransceivers(const std::function<void(TransceiverView &)> &change);

  private:
    [[nodiscard]] std::optional<Read> FindShown(DescriptionKind kind) const RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);

    [[nodiscard]] std::optional<Read> FindCached(DescriptionKind kind, std::optional<uint64_t> mailbox) const
        RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);

    std::shared_ptr<RTCSessionDescription> FindOrCreateWrapper(const Read &current, bool replaceIfSdpChanged)
        RTC_EXCLUSIVE_LOCKS_REQUIRED(_mutex);

    mutable std::mutex _mutex;
    std::vector<std::pair<const webrtc::SessionDescriptionInterface *, std::shared_ptr<RTCSessionDescription>>>
        _wrappers RTC_GUARDED_BY(_mutex);
    uint64_t _generation RTC_GUARDED_BY(_mutex) = 0;
    std::array<uint64_t, kKinds> _lastReturnedGeneration RTC_GUARDED_BY(_mutex){};
    std::array<std::optional<CachedRead>, kKinds> _cachedReads RTC_GUARDED_BY(_mutex);
    std::map<uint64_t, Snapshot> _snapshots RTC_GUARDED_BY(_mutex);
    uint64_t _lastSnapshot RTC_GUARDED_BY(_mutex) = 0;
    std::optional<Snapshot> _shown RTC_GUARDED_BY(_mutex){std::in_place};
    uint64_t _shownGeneration RTC_GUARDED_BY(_mutex) = 0;
    std::atomic<uint64_t> _completedOperationSnapshot{0};
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_DESCRIPTION_VIEWS_H_
