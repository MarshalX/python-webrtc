//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "sframe.h"

#include <array>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <memory>
#include <optional>
#include <string_view>

#include <pybind11/pybind11.h>

#include "big_endian.h"
#include "boringssl.h"

namespace python_webrtc {

  // spec: Nh, Nka, Nk and Nt of RFC 9605 Section 4.5, whose Nn is 12 for all
  struct SFrameKey::Suite {
    SFrameCipherSuite id;
    const EVP_MD *(*hash)();
    size_t hashSize;
    size_t encryptionKeySize;
    size_t keySize;
    size_t tagSize;
    const EVP_CIPHER *(*ctr)();
    const EVP_AEAD *(*gcm)();
  };

  struct SFrameKey::AeadContext {
    EVP_AEAD_CTX *ctx;

    explicit AeadContext(EVP_AEAD_CTX *context) : ctx(context) {}

    ~AeadContext() { EVP_AEAD_CTX_free(ctx); }

    AeadContext(const AeadContext &) = delete;
    AeadContext &operator=(const AeadContext &) = delete;
  };

  namespace {

    constexpr size_t kNonceSize = 12;
    constexpr size_t kAesBlockSize = 16;
    constexpr size_t kMaxHashSize = 64;

    using Suite = SFrameKey::Suite;
    using Cipher = SFrameCipherSuite;

    // NOLINTBEGIN(cppcoreguidelines-avoid-magic-numbers,readability-magic-numbers): the table of the RFC
    const std::array<Suite, 8> kSuites{{
        {.id = Cipher::kAes128CtrHmacSha256_80,
         .hash = EVP_sha256,
         .hashSize = 32,
         .encryptionKeySize = 16,
         .keySize = 48,
         .tagSize = 10,
         .ctr = EVP_aes_128_ctr,
         .gcm = nullptr},
        {.id = Cipher::kAes128CtrHmacSha256_64,
         .hash = EVP_sha256,
         .hashSize = 32,
         .encryptionKeySize = 16,
         .keySize = 48,
         .tagSize = 8,
         .ctr = EVP_aes_128_ctr,
         .gcm = nullptr},
        {.id = Cipher::kAes128CtrHmacSha256_32,
         .hash = EVP_sha256,
         .hashSize = 32,
         .encryptionKeySize = 16,
         .keySize = 48,
         .tagSize = 4,
         .ctr = EVP_aes_128_ctr,
         .gcm = nullptr},
        {.id = Cipher::kAes128GcmSha256_128,
         .hash = EVP_sha256,
         .hashSize = 32,
         .encryptionKeySize = 0,
         .keySize = 16,
         .tagSize = 16,
         .ctr = nullptr,
         .gcm = EVP_aead_aes_128_gcm},
        {.id = Cipher::kAes256GcmSha512_128,
         .hash = EVP_sha512,
         .hashSize = 64,
         .encryptionKeySize = 0,
         .keySize = 32,
         .tagSize = 16,
         .ctr = nullptr,
         .gcm = EVP_aead_aes_256_gcm},
        {.id = Cipher::kAes256CtrHmacSha512_80,
         .hash = EVP_sha512,
         .hashSize = 64,
         .encryptionKeySize = 32,
         .keySize = 96,
         .tagSize = 10,
         .ctr = EVP_aes_256_ctr,
         .gcm = nullptr},
        {.id = Cipher::kAes256CtrHmacSha512_64,
         .hash = EVP_sha512,
         .hashSize = 64,
         .encryptionKeySize = 32,
         .keySize = 96,
         .tagSize = 8,
         .ctr = EVP_aes_256_ctr,
         .gcm = nullptr},
        {.id = Cipher::kAes256CtrHmacSha512_32,
         .hash = EVP_sha512,
         .hashSize = 64,
         .encryptionKeySize = 32,
         .keySize = 96,
         .tagSize = 4,
         .ctr = EVP_aes_256_ctr,
         .gcm = nullptr},
    }};
    // NOLINTEND(cppcoreguidelines-avoid-magic-numbers,readability-magic-numbers)

    const Suite *FindSuite(SFrameCipherSuite id) {
      for (const auto &suite : kSuites) {
        if (suite.id == id) {
          return &suite;
        }
      }
      return nullptr;
    }

    std::array<uint8_t, kNonceSize> Nonce(const Octets &salt, uint64_t counter) {
      std::array<uint8_t, kNonceSize> nonce{};
      for (size_t i = 0; i < kNonceSize; ++i) {
        const size_t shift = kNonceSize - 1 - i;
        const auto byte = shift < sizeof(counter) ? static_cast<uint8_t>(counter >> (kBitsPerByte * shift)) : 0;
        nonce.at(i) = static_cast<uint8_t>(salt.at(i) ^ byte);
      }
      return nonce;
    }

    bool AesCtr(const Suite &suite, OctetSpan key, const std::array<uint8_t, kNonceSize> &nonce, OctetSpan input,
                uint8_t *out) {
      if (input.empty()) {
        return true;
      }
      if (input.size() > static_cast<size_t>(std::numeric_limits<int>::max())) {
        return false;
      }
      std::array<uint8_t, kAesBlockSize> block{};
      std::memcpy(block.data(), nonce.data(), nonce.size());
      const std::unique_ptr<EVP_CIPHER_CTX, decltype(&EVP_CIPHER_CTX_free)> ctx(EVP_CIPHER_CTX_new(),
                                                                                &EVP_CIPHER_CTX_free);
      int written = 0;
      return ctx && EVP_EncryptInit_ex(ctx.get(), suite.ctr(), nullptr, key.data(), block.data()) == 1 &&
             EVP_EncryptUpdate(ctx.get(), out, &written, input.data(), static_cast<int>(input.size())) == 1 &&
             static_cast<size_t>(written) == input.size();
    }

    // spec: compute_tag of RFC 9605 Section 4.5.1, the first Nt bytes of the HMAC
    std::optional<std::array<uint8_t, kMaxHashSize>> CtrTag(const Suite &suite, OctetSpan authKey,
                                                            const std::array<uint8_t, kNonceSize> &nonce, OctetSpan aad,
                                                            OctetSpan ciphertext) {
      Octets data;
      data.reserve((3 * sizeof(uint64_t)) + nonce.size() + aad.size() + ciphertext.size());
      AppendBigEndian(data, aad.size(), sizeof(uint64_t));
      AppendBigEndian(data, ciphertext.size(), sizeof(uint64_t));
      AppendBigEndian(data, suite.tagSize, sizeof(uint64_t));
      data.insert(data.end(), nonce.begin(), nonce.end());
      data.insert(data.end(), aad.begin(), aad.end());
      data.insert(data.end(), ciphertext.begin(), ciphertext.end());
      std::array<uint8_t, kMaxHashSize> tag{};
      unsigned int size = 0;
      if (HMAC(suite.hash(), authKey.data(), authKey.size(), data.data(), data.size(), tag.data(), &size) == nullptr ||
          size != suite.hashSize) {
        return std::nullopt;
      }
      return tag;
    }

    Octets Label(std::string_view prefix, uint64_t keyId, SFrameCipherSuite suite) {
      Octets label(prefix.begin(), prefix.end());
      AppendBigEndian(label, keyId, sizeof(keyId));
      AppendBigEndian(label, static_cast<uint16_t>(suite), sizeof(uint16_t));
      return label;
    }

  } // namespace

  SFrameCipherSuite CipherSuiteOf(int id) {
    for (const auto &suite : kSuites) {
      if (static_cast<int>(suite.id) == id) {
        return suite.id;
      }
    }
    throw pybind11::value_error("Unknown SFrame cipher suite");
  }

  SFrameKey::SFrameKey(const Suite &suite, uint64_t keyId) : _suite(suite), _keyId(keyId) {}

  SFrameKey::~SFrameKey() {
    OPENSSL_cleanse(_key.data(), _key.size());
    OPENSSL_cleanse(_salt.data(), _salt.size());
  }

  size_t SFrameKey::TagSize() const {
    return _suite.tagSize;
  }

  std::shared_ptr<const SFrameKey> SFrameKey::Derive(SFrameCipherSuite id, uint64_t keyId, OctetSpan baseKey) {
    const Suite *suite = FindSuite(id);
    if (suite == nullptr) {
      return nullptr;
    }
    // libwebrtc: a null HMAC key means the previous one in its BoringSSL, so the empty salt has an address
    static constexpr uint8_t kNoSalt = 0;
    std::array<uint8_t, kMaxHashSize> secret{};
    size_t secretSize = 0;
    const std::shared_ptr<SFrameKey> key(new SFrameKey(*suite, keyId));
    key->_key.resize(suite->keySize);
    key->_salt.resize(kNonceSize);
    const auto keyLabel = Label("SFrame 1.0 Secret key ", keyId, id);
    const auto saltLabel = Label("SFrame 1.0 Secret salt ", keyId, id);
    const bool derived =
        HKDF_extract(secret.data(), &secretSize, suite->hash(), baseKey.data(), baseKey.size(), &kNoSalt, 0) == 1 &&
        HKDF_expand(key->_key.data(), key->_key.size(), suite->hash(), secret.data(), secretSize, keyLabel.data(),
                    keyLabel.size()) == 1 &&
        HKDF_expand(key->_salt.data(), key->_salt.size(), suite->hash(), secret.data(), secretSize, saltLabel.data(),
                    saltLabel.size()) == 1;
    OPENSSL_cleanse(secret.data(), secret.size());
    if (!derived) {
      return nullptr;
    }
    if (suite->gcm != nullptr) {
      auto *ctx = EVP_AEAD_CTX_new(suite->gcm(), key->_key.data(), key->_key.size(), suite->tagSize);
      if (ctx == nullptr) {
        return nullptr;
      }
      key->_aead = std::make_unique<AeadContext>(ctx);
    }
    return key;
  }

  // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): in the order of the RFC
  std::optional<Octets> SFrameKey::Encrypt(uint64_t counter, OctetSpan metadata, OctetSpan plaintext) const {
    Octets out;
    AppendSFrameHeader(out, _keyId, counter);
    const size_t headerSize = out.size();
    Octets aad(out);
    aad.insert(aad.end(), metadata.begin(), metadata.end());
    const auto nonce = Nonce(_salt, counter);
    out.resize(headerSize + plaintext.size() + _suite.tagSize);
    uint8_t *ciphertext = out.data() + headerSize;
    if (_aead) {
      size_t written = 0;
      if (EVP_AEAD_CTX_seal(_aead->ctx, ciphertext, &written, out.size() - headerSize, nonce.data(), nonce.size(),
                            plaintext.data(), plaintext.size(), aad.data(), aad.size()) != 1 ||
          written != out.size() - headerSize) {
        return std::nullopt;
      }
      return out;
    }
    const OctetSpan key(_key);
    if (!AesCtr(_suite, key.first(_suite.encryptionKeySize), nonce, plaintext, ciphertext)) {
      return std::nullopt;
    }
    const auto tag = CtrTag(_suite, key.subspan(_suite.encryptionKeySize), nonce, aad, {ciphertext, plaintext.size()});
    if (!tag) {
      return std::nullopt;
    }
    std::memcpy(ciphertext + plaintext.size(), tag->data(), _suite.tagSize);
    return out;
  }

  std::optional<Octets> SFrameKey::Decrypt(const SFrameHeader &header, OctetSpan metadata,
                                           OctetSpan sframeCiphertext) const {
    if (sframeCiphertext.size() < header.size + _suite.tagSize) {
      return std::nullopt;
    }
    Octets aad(sframeCiphertext.begin(), sframeCiphertext.begin() + static_cast<ptrdiff_t>(header.size));
    aad.insert(aad.end(), metadata.begin(), metadata.end());
    const auto nonce = Nonce(_salt, header.counter);
    const auto ciphertext = sframeCiphertext.subspan(header.size);
    const size_t plaintextSize = ciphertext.size() - _suite.tagSize;
    Octets plaintext(plaintextSize);
    if (_aead) {
      size_t written = 0;
      if (EVP_AEAD_CTX_open(_aead->ctx, plaintext.data(), &written, plaintext.size(), nonce.data(), nonce.size(),
                            ciphertext.data(), ciphertext.size(), aad.data(), aad.size()) != 1 ||
          written != plaintextSize) {
        return std::nullopt;
      }
      return plaintext;
    }
    const OctetSpan key(_key);
    const auto inner = ciphertext.first(plaintextSize);
    const auto tag = CtrTag(_suite, key.subspan(_suite.encryptionKeySize), nonce, aad, inner);
    if (!tag || CRYPTO_memcmp(tag->data(), ciphertext.data() + plaintextSize, _suite.tagSize) != 0) {
      return std::nullopt;
    }
    if (!AesCtr(_suite, key.first(_suite.encryptionKeySize), nonce, inner, plaintext.data())) {
      return std::nullopt;
    }
    return plaintext;
  }

} // namespace python_webrtc
