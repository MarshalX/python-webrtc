//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_DATA_CHANNEL_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_DATA_CHANNEL_H_

#include <atomic>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <api/data_channel_interface.h>
#include <rtc_base/copy_on_write_buffer.h>
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

#include "../enums/enums.h"
#include "../utils/binding.h"
#include "../utils/locked_function.h"
#include "../utils/native_object.h"
#include "../utils/surfaced.h"
#include "peer_connection_factory.h"
#include "registry.h"

namespace python_webrtc {

  class RTCDataChannel : public webrtc::DataChannelObserver,
                         public NativeObject<RTCDataChannel>,
                         public Emitter<RTCDataChannel> {
  public:
    static constexpr const char *kName = "RTCDataChannel";

    using DataState = webrtc::DataChannelInterface::DataState;

    RTCDataChannel(std::shared_ptr<PeerConnectionFactory> factory,
                   webrtc::scoped_refptr<webrtc::DataChannelInterface> channel);

    ~RTCDataChannel() override;

    RTCDataChannel(const RTCDataChannel &) = delete;
    RTCDataChannel &operator=(const RTCDataChannel &) = delete;

    static void Init(pybind11::module &m);

    static Registry<RTCDataChannel, webrtc::DataChannelInterface> &registry();

    webrtc::scoped_refptr<webrtc::DataChannelInterface> channel() { return _channel; }

    // libwebrtc: it calls the observer on the network thread then, without a hop to the signaling thread
    bool IsOkToCallOnTheNetworkThread() override { return true; }

    void OnStateChange() override RTC_RUN_ON(_factory->workerThread());

    void OnMessage(const webrtc::DataBuffer &buffer) override RTC_RUN_ON(_factory->workerThread());

    void OnBufferedAmountChange(uint64_t sentDataSize) override RTC_RUN_ON(_factory->workerThread());

    void OnAnnounced();

    void OnPeerConnectionClosed();

    void SetMaxMessageSizeGetter(std::function<std::optional<double>()> getter);

    void SetClosedCallback(std::function<void()> callback);

    std::string GetLabel();

    bool GetOrdered();

    std::optional<int> GetMaxPacketLifeTime();

    std::optional<int> GetMaxRetransmits();

    std::string GetProtocol();

    bool GetNegotiated();

    std::optional<int> GetId();

    webrtc::Priority GetPriority();

    DataState GetReadyState();

    void SurfaceState(DataState state);

    bool GetOpenDelivered();

    uint64_t GetBufferedAmount();

    uint64_t GetBufferedAmountLowThreshold();

    void SetBufferedAmountLowThreshold(uint64_t threshold);

    std::string GetBinaryType();

    void SetBinaryType(const std::string &binaryType);

    using DroppedToThreshold = bool;

    DroppedToThreshold DecreaseBufferedAmount(uint64_t sent);

    using IsOnlyQueuedMessage = bool;

    IsOnlyQueuedMessage Send(std::string_view data, bool binary);

    void Close();

    class SentBytes {
    public:
      SentBytes(std::weak_ptr<RTCDataChannel> channel, uint64_t size);
      ~SentBytes();

      SentBytes(const SentBytes &) = delete;
      SentBytes &operator=(const SentBytes &) = delete;

      uint64_t Deliver();

    private:
      const std::weak_ptr<RTCDataChannel> _channel;
      std::atomic<uint64_t> _size;
    };

  private:
    void SendNow(webrtc::DataBuffer buffer);
    void SendOutgoingInOneTask() RTC_RUN_ON(_factory->workerThread());

    void SetStateLocked(DataState state) RTC_EXCLUSIVE_LOCKS_REQUIRED(_closeMutex);

    std::shared_ptr<PeerConnectionFactory> _factory;
    webrtc::scoped_refptr<webrtc::DataChannelInterface> _channel;

    std::atomic<uint64_t> _bufferedAmountLowThreshold{0};
    std::atomic<bool> _deliversBlobs{false};
    std::atomic<uint64_t> _bufferedAmount{0};
    std::atomic<bool> _connectionClosed{false};
    DataState _lastState RTC_GUARDED_BY(_closeMutex) = DataState::kConnecting;
    std::deque<webrtc::DataBuffer> _heldUntilOpen RTC_GUARDED_BY(_closeMutex);
    std::mutex _outgoingMutex;
    std::vector<webrtc::DataBuffer> _outgoing RTC_GUARDED_BY(_outgoingMutex);

    Surfaced<DataState> _surfacedState;
    std::mutex _closeMutex;
    // spec: close() shows the closing state right away, without a closing event
    bool _closeRequested RTC_GUARDED_BY(_closeMutex) = false;
    bool _openDelivered RTC_GUARDED_BY(_closeMutex) = false;
    bool _closeOnceOpen RTC_GUARDED_BY(_closeMutex) = false;

    LockedFunction<std::optional<double>()> _maxMessageSizeGetter;
    LockedFunction<void()> _closedCallback;
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_DATA_CHANNEL_H_
