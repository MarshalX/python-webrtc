//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "sframe.h"

#include <cstddef>
#include <cstdint>
#include <limits>
#include <memory>
#include <mutex>
#include <optional>
#include <tuple>
#include <utility>

#include <pybind11/stl.h>

#include "../utils/buffer.h"
#include "../utils/gil.h"
#include "big_endian.h"

namespace python_webrtc {

  namespace {

    constexpr uint8_t kExtendedFlag = 0x08;
    constexpr uint8_t kValueMask = 0x07;
    constexpr int kKeyIdShift = 4;

    size_t MinimalSize(uint64_t value) {
      size_t size = 1;
      while (size < sizeof(value) && (value >> (kBitsPerByte * size)) != 0) {
        ++size;
      }
      return size;
    }

    std::pair<uint8_t, size_t> HeaderField(uint64_t value) {
      if (value <= kValueMask) {
        return {static_cast<uint8_t>(value), 0};
      }
      const size_t size = MinimalSize(value);
      return {static_cast<uint8_t>(kExtendedFlag | (size - 1)), size};
    }

  } // namespace

  void AppendSFrameHeader(Octets &out, uint64_t keyId, uint64_t counter) {
    const auto [keyIdBits, keyIdSize] = HeaderField(keyId);
    const auto [counterBits, counterSize] = HeaderField(counter);
    out.push_back(static_cast<uint8_t>((keyIdBits << kKeyIdShift) | counterBits));
    AppendBigEndian(out, keyId, keyIdSize);
    AppendBigEndian(out, counter, counterSize);
  }

  std::optional<SFrameHeader> ParseSFrameHeader(OctetSpan data) {
    if (data.empty()) {
      return std::nullopt;
    }
    SFrameHeader header;
    header.size = 1;
    auto field = [&](uint8_t bits, uint64_t &value) {
      if ((bits & kExtendedFlag) == 0) {
        value = bits & kValueMask;
        return true;
      }
      const size_t size = (bits & kValueMask) + 1U;
      if (data.size() - header.size < size) {
        return false;
      }
      value = 0;
      for (size_t i = 0; i < size; ++i) {
        value = (value << kBitsPerByte) | data[header.size + i];
      }
      header.size += size;
      return true;
    };
    const uint8_t config = data[0];
    if (!field(static_cast<uint8_t>(config >> kKeyIdShift), header.keyId) ||
        !field(static_cast<uint8_t>(config & (kExtendedFlag | kValueMask)), header.counter)) {
      return std::nullopt;
    }
    return header;
  }

  bool SFrameContext::SetEncryptionKey(OctetSpan key, uint64_t keyId) {
    auto derived = SFrameKey::Derive(_suite, keyId, key);
    if (!derived) {
      return false;
    }
    const std::scoped_lock lock(_mutex);
    _encryptionKey = std::move(derived);
    return true;
  }

  bool SFrameContext::AddDecryptionKey(OctetSpan key, uint64_t keyId) {
    auto derived = SFrameKey::Derive(_suite, keyId, key);
    if (!derived) {
      return false;
    }
    const std::scoped_lock lock(_mutex);
    _decryptionKeys[keyId] = std::move(derived);
    return true;
  }

  void SFrameContext::RemoveDecryptionKey(uint64_t keyId) {
    std::shared_ptr<const SFrameKey> removed;
    const std::scoped_lock lock(_mutex);
    auto it = _decryptionKeys.find(keyId);
    if (it != _decryptionKeys.end()) {
      removed = std::move(it->second);
      _decryptionKeys.erase(it);
    }
  }

  void SFrameContext::SkipCounters(uint64_t next) {
    const std::scoped_lock lock(_mutex);
    _counter = next;
  }

  std::optional<Octets> SFrameContext::Encrypt(OctetSpan plaintext) {
    std::shared_ptr<const SFrameKey> key;
    uint64_t counter = 0;
    {
      const std::scoped_lock lock(_mutex);
      if (!_encryptionKey || _countersUsedUp) {
        return std::nullopt;
      }
      key = _encryptionKey;
      counter = _counter;
      if (_counter == std::numeric_limits<uint64_t>::max()) {
        _countersUsedUp = true;
      } else {
        ++_counter;
      }
    }
    return key->Encrypt(counter, {}, plaintext);
  }

  SFrameContext::Decrypted SFrameContext::Decrypt(OctetSpan ciphertext) {
    Decrypted result;
    const auto header = ParseSFrameHeader(ciphertext);
    if (!header) {
      result.error = SFrameError::kSyntax;
      return result;
    }
    std::shared_ptr<const SFrameKey> key;
    {
      const std::scoped_lock lock(_mutex);
      auto it = _decryptionKeys.find(header->keyId);
      if (it != _decryptionKeys.end()) {
        key = it->second;
      }
    }
    if (!key) {
      result.error = SFrameError::kKeyId;
      result.keyId = header->keyId;
      return result;
    }
    if (ciphertext.size() < header->size + key->TagSize()) {
      result.error = SFrameError::kSyntax;
      return result;
    }
    auto plaintext = key->Decrypt(*header, {}, ciphertext);
    if (!plaintext) {
      result.error = SFrameError::kAuthentication;
      return result;
    }
    result.data = std::move(*plaintext);
    return result;
  }

  // NOLINTNEXTLINE(readability-function-size): a list of bindings
  void SFrameContext::Init(pybind11::module &m) {
    m.def(
        "_sframeHeader",
        // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): in the order of the header
        [](uint64_t keyId, uint64_t counter) {
          Octets out;
          AppendSFrameHeader(out, keyId, counter);
          return Bytes(out.data(), out.size());
        },
        pybind11::arg("keyId"), pybind11::arg("counter"));
    m.def(
        "_sframeParseHeader",
        [](const pybind11::buffer &data) -> std::optional<std::tuple<uint64_t, uint64_t, size_t>> {
          pybind11::buffer_info info;
          auto header = ParseSFrameHeader(BufferSpan(data, info));
          if (!header) {
            return std::nullopt;
          }
          return std::make_tuple(header->keyId, header->counter, header->size);
        },
        pybind11::arg("data"));
    m.def(
        "_sframeDerive",
        [](int cipherSuite, const pybind11::buffer &baseKey, uint64_t keyId) {
          pybind11::buffer_info info;
          auto key = SFrameKey::Derive(CipherSuiteOf(cipherSuite), keyId, BufferSpan(baseKey, info));
          if (!key) {
            throw pybind11::value_error("The key can't be derived");
          }
          return std::make_pair(Bytes(key->Key().data(), key->Key().size()),
                                Bytes(key->Salt().data(), key->Salt().size()));
        },
        pybind11::arg("cipherSuite"), pybind11::arg("baseKey"), pybind11::arg("keyId"));
    m.def(
        "_sframeEncrypt",
        // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): in the order of the RFC
        [](int cipherSuite, const pybind11::buffer &baseKey, uint64_t keyId, uint64_t counter,
           const pybind11::buffer &metadata, const pybind11::buffer &plaintext) {
          pybind11::buffer_info keyInfo;
          pybind11::buffer_info metadataInfo;
          pybind11::buffer_info plaintextInfo;
          auto key = SFrameKey::Derive(CipherSuiteOf(cipherSuite), keyId, BufferSpan(baseKey, keyInfo));
          auto out =
              key ? key->Encrypt(counter, BufferSpan(metadata, metadataInfo), BufferSpan(plaintext, plaintextInfo))
                  : std::nullopt;
          if (!out) {
            throw pybind11::value_error("The plaintext can't be encrypted");
          }
          return Bytes(out->data(), out->size());
        },
        pybind11::arg("cipherSuite"), pybind11::arg("baseKey"), pybind11::arg("keyId"), pybind11::arg("counter"),
        pybind11::arg("metadata"), pybind11::arg("plaintext"));
    m.def(
        "_sframeDecrypt",
        [](int cipherSuite, const pybind11::buffer &baseKey, const pybind11::buffer &metadata,
           const pybind11::buffer &ciphertext) -> std::optional<pybind11::bytes> {
          pybind11::buffer_info keyInfo;
          pybind11::buffer_info metadataInfo;
          pybind11::buffer_info ciphertextInfo;
          const auto data = BufferSpan(ciphertext, ciphertextInfo);
          const auto header = ParseSFrameHeader(data);
          if (!header) {
            return std::nullopt;
          }
          auto key = SFrameKey::Derive(CipherSuiteOf(cipherSuite), header->keyId, BufferSpan(baseKey, keyInfo));
          auto out = key ? key->Decrypt(*header, BufferSpan(metadata, metadataInfo), data) : std::nullopt;
          if (!out) {
            return std::nullopt;
          }
          return Bytes(out->data(), out->size());
        },
        pybind11::arg("cipherSuite"), pybind11::arg("baseKey"), pybind11::arg("metadata"), pybind11::arg("ciphertext"));
  }

} // namespace python_webrtc
