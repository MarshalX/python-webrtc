//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "description_views.h"

#include <algorithm>
#include <iterator>

namespace python_webrtc {

  static constexpr size_t kMaxSnapshotsNotShownYet = 32;

  DescriptionViews::Found DescriptionViews::Find(DescriptionKind kind, std::optional<uint64_t> mailbox) const {
    const std::scoped_lock lock(_mutex);
    if (auto shown = FindShown(kind)) {
      return {.read = std::move(shown), .shown = true, .generation = _generation};
    }
    return {.read = FindCached(kind, mailbox), .generation = _generation};
  }

  std::optional<DescriptionViews::Read> DescriptionViews::FindShown(DescriptionKind kind) const {
    if (!_shown || _shownGeneration != _generation) {
      return std::nullopt;
    }
    return Read{.view = _shown->kinds[static_cast<size_t>(kind)], .live = _shown->live};
  }

  std::optional<DescriptionViews::Read> DescriptionViews::FindCached(DescriptionKind kind,
                                                                     std::optional<uint64_t> mailbox) const {
    const auto &cached = _cachedReads[static_cast<size_t>(kind)];
    if (!cached || cached->generation != _generation || cached->mailbox != mailbox) {
      return std::nullopt;
    }
    return cached->read;
  }

  void DescriptionViews::Cache(DescriptionKind kind, CachedRead read) {
    const std::scoped_lock lock(_mutex);
    _cachedReads[static_cast<size_t>(kind)] = std::move(read);
  }

  std::shared_ptr<RTCSessionDescription> DescriptionViews::WrapperOf(DescriptionKind kind, const Read &current,
                                                                     bool replaceIfSdpChanged) {
    const std::scoped_lock lock(_mutex);
    auto &lastReturned = _lastReturnedGeneration[static_cast<size_t>(kind)];
    const bool changedSinceReturned = lastReturned != _generation;
    lastReturned = _generation;
    return FindOrCreateWrapper(current, replaceIfSdpChanged || changedSinceReturned);
  }

  std::shared_ptr<RTCSessionDescription> DescriptionViews::FindOrCreateWrapper(const Read &current,
                                                                               bool replaceIfSdpChanged) {
    const auto &[view, live] = current;
    // libwebrtc: a new description may reuse the address of one that isn't set anymore, which is forgotten
    std::vector<std::pair<const webrtc::SessionDescriptionInterface *, std::shared_ptr<RTCSessionDescription>>> kept;
    std::shared_ptr<RTCSessionDescription> result;
    for (auto &entry : _wrappers) {
      if (std::ranges::find(live, entry.first) == live.end()) {
        continue;
      }
      const auto &init = entry.second->init();
      if (view.init && entry.first == view.description && init.type == view.init->type &&
          (!replaceIfSdpChanged || init.sdp == view.init->sdp)) {
        result = entry.second;
      }
      kept.push_back(std::move(entry));
    }
    if (view.init && !result) {
      result = std::make_shared<RTCSessionDescription>(*view.init);
      kept.emplace_back(view.description, result);
    }
    std::swap(_wrappers, kept);
    return result;
  }

  uint64_t DescriptionViews::Keep(Snapshot snapshot) {
    const std::scoped_lock lock(_mutex);
    auto id = ++_lastSnapshot;
    _snapshots.emplace(id, std::move(snapshot));
    while (_snapshots.size() > kMaxSnapshotsNotShownYet) {
      _snapshots.erase(_snapshots.begin());
    }
    return id;
  }

  void DescriptionViews::Show(std::optional<uint64_t> eventSnapshot) {
    const std::scoped_lock lock(_mutex);
    auto it = _snapshots.find(eventSnapshot.value_or(_completedOperationSnapshot));
    if (it == _snapshots.end()) {
      return;
    }
    _shown = std::move(it->second);
    _shownGeneration = _generation;
    _snapshots.erase(_snapshots.begin(), std::next(it));
  }

  void DescriptionViews::ShowLiveState() {
    const std::scoped_lock lock(_mutex);
    _shown.reset();
  }

  void DescriptionViews::Outdate() {
    const std::scoped_lock lock(_mutex);
    ++_generation;
  }

  DescriptionViews::ShownTransceiver DescriptionViews::TransceiverOf(const RTCRtpSender &sender) const {
    const std::scoped_lock lock(_mutex);
    if (!_shown) {
      return {};
    }
    auto it = std::ranges::find_if(_shown->transceivers,
                                   [&](const TransceiverView &view) { return view.sender.get() == &sender; });
    if (it == _shown->transceivers.end()) {
      return {.showsSnapshot = true};
    }
    return {.showsSnapshot = true, .state = it->state};
  }

  void DescriptionViews::ChangeTransceivers(const std::function<void(TransceiverView &)> &change) {
    const std::scoped_lock lock(_mutex);
    if (_shown) {
      std::ranges::for_each(_shown->transceivers, change);
    }
    for (auto &entry : _snapshots) {
      std::ranges::for_each(entry.second.transceivers, change);
    }
  }

} // namespace python_webrtc
