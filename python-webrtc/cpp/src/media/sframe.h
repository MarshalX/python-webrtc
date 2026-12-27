//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_MEDIA_SFRAME_H_
#define PYTHON_WEBRTC_MEDIA_SFRAME_H_

#include <cstdint>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <vector>

#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

namespace python_webrtc {

  using Octets = std::vector<uint8_t>;
  using OctetSpan = std::span<const uint8_t>;

  // spec: identifiers of RFC 9605 Section 4.5 and draft-barnes-sframe-iana-256
  enum class SFrameCipherSuite : uint8_t {
    kAes128CtrHmacSha256_80 = 1,
    kAes128CtrHmacSha256_64 = 2,
    kAes128CtrHmacSha256_32 = 3,
    kAes128GcmSha256_128 = 4,
    kAes256GcmSha512_128 = 5,
    kAes256CtrHmacSha512_80 = 6,
    kAes256CtrHmacSha512_64 = 7,
    kAes256CtrHmacSha512_32 = 8,
  };

  enum class SFrameError : uint8_t { kAuthentication, kKeyId, kSyntax };

  struct SFrameHeader {
    uint64_t keyId = 0;
    uint64_t counter = 0;
    size_t size = 0;
  };

  SFrameCipherSuite CipherSuiteOf(int id);

  void AppendSFrameHeader(Octets &out, uint64_t keyId, uint64_t counter);

  std::optional<SFrameHeader> ParseSFrameHeader(OctetSpan data);

  class SFrameKey {
  public:
    static std::shared_ptr<const SFrameKey> Derive(SFrameCipherSuite id, uint64_t keyId, OctetSpan baseKey);

    ~SFrameKey();

    SFrameKey(const SFrameKey &) = delete;
    SFrameKey &operator=(const SFrameKey &) = delete;

    [[nodiscard]] const Octets &Key() const { return _key; }

    [[nodiscard]] const Octets &Salt() const { return _salt; }

    [[nodiscard]] std::optional<Octets> Encrypt(uint64_t counter, OctetSpan metadata, OctetSpan plaintext) const;

    [[nodiscard]] std::optional<Octets> Decrypt(const SFrameHeader &header, OctetSpan metadata,
                                                OctetSpan sframeCiphertext) const;

    [[nodiscard]] size_t TagSize() const;

    struct Suite;

  private:
    SFrameKey(const Suite &suite, uint64_t keyId);

    const Suite &_suite;
    const uint64_t _keyId;
    Octets _key;
    Octets _salt;
    struct AeadContext;
    std::unique_ptr<AeadContext> _aead;
  };

  class SFrameContext {
  public:
    explicit SFrameContext(SFrameCipherSuite suite) : _suite(suite) {}

    bool SetEncryptionKey(OctetSpan key, uint64_t keyId);

    bool AddDecryptionKey(OctetSpan key, uint64_t keyId);

    void RemoveDecryptionKey(uint64_t keyId);

    // spec: the counters run out after 2**64 frames, where only a test that skips to the end gets
    void SkipCounters(uint64_t next);

    std::optional<Octets> Encrypt(OctetSpan plaintext);

    struct Decrypted {
      Octets data;
      std::optional<SFrameError> error;
      std::optional<uint64_t> keyId;
    };

    Decrypted Decrypt(OctetSpan ciphertext);

    static void Init(pybind11::module &m);

  private:
    const SFrameCipherSuite _suite;

    std::mutex _mutex;
    std::shared_ptr<const SFrameKey> _encryptionKey RTC_GUARDED_BY(_mutex);
    // spec: a counter is never reused, whatever the key
    uint64_t _counter RTC_GUARDED_BY(_mutex) = 0;
    bool _countersUsedUp RTC_GUARDED_BY(_mutex) = false;
    std::map<uint64_t, std::shared_ptr<const SFrameKey>> _decryptionKeys RTC_GUARDED_BY(_mutex);
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_MEDIA_SFRAME_H_
