//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_UTILS_LIBWEBRTC_THREAD_H_
#define PYTHON_WEBRTC_UTILS_LIBWEBRTC_THREAD_H_

#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <utility>

#include <pybind11/pybind11.h>

#include <rtc_base/thread_annotations.h>

#if defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_THREAD__)
#define WRTC_SANITIZED
#elif defined(__has_feature)
#if __has_feature(address_sanitizer) || __has_feature(thread_sanitizer)
#define WRTC_SANITIZED
#endif
#endif
#ifdef __SANITIZE_THREAD__
#define WRTC_THREAD_SANITIZED
#elif defined(__has_feature)
#if __has_feature(thread_sanitizer)
#define WRTC_THREAD_SANITIZED
#endif
#endif

namespace python_webrtc {

  inline int &HeldTrackedLocks() {
    static thread_local int held = 0;
    return held;
  }

  template <typename M>
  class RTC_SCOPED_LOCKABLE TrackedLock {
  public:
    explicit TrackedLock(M &mutex) RTC_EXCLUSIVE_LOCK_FUNCTION(mutex) : _lock(mutex) { HeldTrackedLocks()++; }

    ~TrackedLock() RTC_UNLOCK_FUNCTION() { HeldTrackedLocks()--; }

    TrackedLock(const TrackedLock &) = delete;
    TrackedLock &operator=(const TrackedLock &) = delete;

  private:
    std::scoped_lock<M> _lock;
  };

#ifdef WRTC_SANITIZED
  inline bool AttachedToPython() {
    return (Py_IsInitialized() != 0) && (PyGILState_Check() != 0);
  }

  inline bool &OnNativeThread() {
    static thread_local bool tagged = false;
    return tagged;
  }

  inline void TagNativeThread() {
    OnNativeThread() = true;
  }

  inline int &InLeafDestruction() {
    static thread_local int destroying = 0;
    return destroying;
  }

  class LeafDestruction {
  public:
    LeafDestruction() { InLeafDestruction()++; }

    ~LeafDestruction() { InLeafDestruction()--; }

    LeafDestruction(const LeafDestruction &) = delete;
    LeafDestruction &operator=(const LeafDestruction &) = delete;
  };

  inline void CheckNativeThreadDetached(const char *where) {
    if (OnNativeThread() && AttachedToPython()) {
      (void)std::fprintf(stderr, "python-webrtc: a native thread is attached to Python at %s\n", where);
      std::abort();
    }
  }
#else
  inline void TagNativeThread() {}

  inline void CheckNativeThreadDetached(const char * /*where*/) {}
#endif

#ifdef WRTC_SANITIZED
  inline void AssertInSanitizerBuilds(bool holds, const char *otherwise) {
    if (!holds) {
      (void)std::fprintf(stderr, "python-webrtc: %s\n", otherwise);
      std::abort();
    }
  }
#else
  inline void AssertInSanitizerBuilds(bool /*holds*/, const char * /*otherwise*/) {}
#endif

  template <typename Thread>
  void AssertRunsOn(Thread *thread) RTC_ASSERT_EXCLUSIVE_LOCK(thread) {
#ifdef WRTC_SANITIZED
    AssertInSanitizerBuilds(thread->IsCurrent(), "running on another thread than annotated");
#endif
  }

  template <typename Thread, typename F>
  decltype(auto) BlockingCallOn(const Thread &thread, F &&function) {
    if (HeldTrackedLocks() > 0 && !thread->IsCurrent()) {
      (void)std::fputs("python-webrtc: blocking on a libwebrtc thread while holding a TrackedLock\n", stderr);
      std::abort();
    }
#ifdef WRTC_SANITIZED
    if (InLeafDestruction() > 0) {
      (void)std::fputs("python-webrtc: blocking on a libwebrtc thread in a leaf's destructor\n", stderr);
      std::abort();
    }
    if (AttachedToPython()) {
      (void)std::fputs("python-webrtc: blocking on a libwebrtc thread while attached to Python\n", stderr);
      std::abort();
    }
#endif
    return thread->BlockingCall(std::forward<F>(function));
  }

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_UTILS_LIBWEBRTC_THREAD_H_
