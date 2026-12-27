//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "rtc_data_channel.h"

#include <utility>

#include <pybind11/stl.h>

#include "../exceptions.h"
#include "../utils/fork.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"
#include "../utils/parking.h"
#include "../utils/text.h"

namespace python_webrtc {

  RTCDataChannel::RTCDataChannel(std::shared_ptr<PeerConnectionFactory> factory,
                                 webrtc::scoped_refptr<webrtc::DataChannelInterface> channel)
      : _factory(std::move(factory)), _channel(std::move(channel)) {
    _surfacedState.Show(DataState::kConnecting);
    // race: posted to come after the datachannel event of an announced channel, emitted on the signaling thread
    _factory->signalingThread()->PostTask(Guard([this]() {
      registry().SetObserver(_channel.get(), this);
      // race: the channel changes state on this thread, so no change is missed between the read and registering
      _factory->workerThread()->PostTask(Guard([this]() {
        DataState state{};
        {
          const std::scoped_lock lock(_closeMutex);
          state = _channel->state();
          SetStateLocked(state);
          if (state != DataState::kOpen && state != DataState::kConnecting) {
            _surfacedState.Show(state);
          }
        }
        if (state == DataState::kOpen) {
          _surfacedState.KeepShowing(IsBound(), DataState::kConnecting);
          Emit("open", state);
        }
        // libwebrtc: registering delivers the messages received meanwhile, so the open event goes first
        _channel->RegisterObserver(this);
      }));
    }));
  }

  RTCDataChannel::~RTCDataChannel() {
    // race: unregistering waits for the network thread, where callbacks run, so none is running or starts after it
    BlockingCallOn(_factory->signalingThread(), [this]() {
      const bool stillTheObserver = registry().TakeObserver(_channel.get(), this);
      if (stillTheObserver) {
        _channel->UnregisterObserver();
      }
    });
    _channel = nullptr;
  }

  void RTCDataChannel::Init(pybind11::module &m) {
    const pybind11::class_<SentBytes, std::shared_ptr<SentBytes>> sentBytes(m, "_SentBytes");
    DefineBinding(pybind11::class_<RTCDataChannel, Binding, std::shared_ptr<RTCDataChannel>>(m, "RTCDataChannel"))
        .def_property_readonly("_id", &RTCDataChannel::Id)
        .def_property_readonly("label", [](RTCDataChannel &self) { return DecodeUtf8(self.GetLabel()); })
        .def_property_readonly("ordered", nogil_fn(&RTCDataChannel::GetOrdered))
        .def_property_readonly("maxPacketLifeTime", nogil_fn(&RTCDataChannel::GetMaxPacketLifeTime))
        .def_property_readonly("maxRetransmits", nogil_fn(&RTCDataChannel::GetMaxRetransmits))
        .def_property_readonly("protocol", [](RTCDataChannel &self) { return DecodeUtf8(self.GetProtocol()); })
        .def_property_readonly("negotiated", nogil_fn(&RTCDataChannel::GetNegotiated))
        .def_property_readonly("id", nogil_fn(&RTCDataChannel::GetId))
        .def_property_readonly("priority", nogil_fn(&RTCDataChannel::GetPriority))
        .def_property_readonly("readyState", nogil_fn(&RTCDataChannel::GetReadyState))
        .def_property_readonly("bufferedAmount", nogil_fn(&RTCDataChannel::GetBufferedAmount))
        .def_property("bufferedAmountLowThreshold", nogil_fn(&RTCDataChannel::GetBufferedAmountLowThreshold),
                      nogil_fn(&RTCDataChannel::SetBufferedAmountLowThreshold))
        .def_property("binaryType", nogil_fn(&RTCDataChannel::GetBinaryType), nogil_fn(&RTCDataChannel::SetBinaryType))
        .def(
            "send",
            // cpython: a bytearray can be resized while the GIL is released, which breaks the view, so only bytes
            [](RTCDataChannel &self, const pybind11::bytes &data, bool binary) {
              const std::string_view view = data;
              const gil_release release;
              return self.Send(view, binary);
            },
            pybind11::arg("data"), pybind11::arg("binary"))
        .def("close", &RTCDataChannel::Close, nogil())
        .def("_surfaceState", &RTCDataChannel::SurfaceState, nogil(), pybind11::arg("state"))
        .def_property_readonly("_openDelivered", nogil_fn(&RTCDataChannel::GetOpenDelivered))
        .def(
            "_decreaseBufferedAmount",
            [](RTCDataChannel &self, SentBytes &sent) { return self.DecreaseBufferedAmount(sent.Deliver()); }, nogil(),
            pybind11::arg("sent"));
  }

  Registry<RTCDataChannel, webrtc::DataChannelInterface> &RTCDataChannel::registry() {
    static ForkLocal<Registry<RTCDataChannel, webrtc::DataChannelInterface>> registry;
    return registry.Get();
  }

  void RTCDataChannel::OnStateChange() {
    AssertRunsOn(_factory->workerThread());
    auto state = _channel->state();
    {
      const std::scoped_lock lock(_closeMutex);
      if (state == _lastState) {
        return;
      }
      auto previous = _lastState;
      SetStateLocked(state);
      const bool shownByClose = _closeRequested && state == DataState::kClosing;
      if (shownByClose) {
        return;
      }
      _surfacedState.KeepShowing(IsBound(), previous);
    }

    switch (state) {
    case DataState::kOpen:
      Emit("open", state);
      break;
    case DataState::kClosing:
      Parking::StopHereIfHeld("datachannel.closing");
      Emit("closing", state);
      break;
    case DataState::kClosed: {
      auto error = _channel->error();
      bool closedLocally = false;
      {
        const std::scoped_lock lock(_closeMutex);
        closedLocally = _closeRequested;
      }
      const bool detailed = error.error_detail() != webrtc::RTCErrorDetailType::NONE;
      const bool failed = !error.ok() && (detailed || !closedLocally);
      if (failed) {
        if (!detailed) {
          error.set_error_detail(webrtc::RTCErrorDetailType::DATA_CHANNEL_FAILURE);
        }
        Emit("error", RTCCallbackException(std::move(error)));
      }
      Emit("close", state);
      if (auto closed = _closedCallback.Get()) {
        _factory->signalingThread()->PostTask(std::move(closed));
      }
      break;
    }
    default:
      break;
    }
  }

  void RTCDataChannel::OnMessage(const webrtc::DataBuffer &buffer) {
    AssertRunsOn(_factory->workerThread());
    // libwebrtc: the buffer is refcounted, so the loop thread shares it without a copy
    EmitConverted("message", [data = buffer.data, binary = buffer.binary]() -> pybind11::object {
      const auto *bytes = data.cdata<char>();
      if (binary) {
        return pybind11::bytes(bytes, data.size());
      }
      return DecodeUtf8(std::string_view(bytes, data.size()));
    });
  }

  void RTCDataChannel::OnBufferedAmountChange(uint64_t sentDataSize) {
    AssertRunsOn(_factory->workerThread());
    Emit("_sent", std::make_shared<SentBytes>(weak_from_this(), sentDataSize));
  }

  RTCDataChannel::SentBytes::SentBytes(std::weak_ptr<RTCDataChannel> channel, uint64_t size)
      : _channel(std::move(channel)), _size(size) {}

  RTCDataChannel::SentBytes::~SentBytes() {
    if (_size > 0) {
      if (auto channel = _channel.lock()) {
        channel->DecreaseBufferedAmount(_size);
      }
    }
  }

  uint64_t RTCDataChannel::SentBytes::Deliver() {
    return _size.exchange(0);
  }

  void RTCDataChannel::OnAnnounced() {
    const std::scoped_lock lock(_closeMutex);
    // spec: a channel announced by the remote peer is open when its datachannel event fires
    if (_lastState == DataState::kConnecting || _lastState == DataState::kOpen) {
      _surfacedState.Show(DataState::kOpen);
    }
  }

  void RTCDataChannel::OnPeerConnectionClosed() {
    _connectionClosed = true;
    Unbind();
    _surfacedState.Clear();
  }

  void RTCDataChannel::SetMaxMessageSizeGetter(std::function<std::optional<double>()> getter) {
    _maxMessageSizeGetter.Set(std::move(getter));
  }

  void RTCDataChannel::SetClosedCallback(std::function<void()> callback) {
    _closedCallback.Set(std::move(callback));
  }

  std::string RTCDataChannel::GetLabel() {
    return _channel->label();
  }

  bool RTCDataChannel::GetOrdered() {
    return _channel->ordered();
  }

  std::optional<int> RTCDataChannel::GetMaxPacketLifeTime() {
    return _channel->maxPacketLifeTime();
  }

  std::optional<int> RTCDataChannel::GetMaxRetransmits() {
    return _channel->maxRetransmitsOpt();
  }

  std::string RTCDataChannel::GetProtocol() {
    return _channel->protocol();
  }

  bool RTCDataChannel::GetNegotiated() {
    return _channel->negotiated();
  }

  std::optional<int> RTCDataChannel::GetId() {
    auto id = _channel->id();
    if (id < 0) {
      return std::nullopt;
    }
    return id;
  }

  webrtc::Priority RTCDataChannel::GetPriority() {
    // spec: the ranges for an incoming channel (https://www.w3.org/TR/webrtc-priority/#rtcdatachannel-processing-steps)
    constexpr int highestVeryLow = 128;
    constexpr int highestLow = 256;
    constexpr int highestMedium = 512;
    const auto value = _channel->priority().value();
    if (value <= highestVeryLow) {
      return webrtc::Priority::kVeryLow;
    }
    if (value <= highestLow) {
      return webrtc::Priority::kLow;
    }
    if (value <= highestMedium) {
      return webrtc::Priority::kMedium;
    }
    return webrtc::Priority::kHigh;
  }

  RTCDataChannel::DataState RTCDataChannel::GetReadyState() {
    auto state = _surfacedState.Read(IsBound(), [this]() { return _channel->state(); });
    const std::scoped_lock lock(_closeMutex);
    const bool closingNotReportedYet =
        _closeRequested && (state == DataState::kConnecting || state == DataState::kOpen);
    if (closingNotReportedYet) {
      return DataState::kClosing;
    }
    return state;
  }

  void RTCDataChannel::SurfaceState(DataState state) {
    const std::scoped_lock lock(_closeMutex);
    const bool queuedBeforeClose = _closeRequested && state == DataState::kOpen;
    if (queuedBeforeClose) {
      return;
    }
    _openDelivered = _openDelivered || state == DataState::kOpen;
    _surfacedState.Show(state);
  }

  bool RTCDataChannel::GetOpenDelivered() {
    const std::scoped_lock lock(_closeMutex);
    return _openDelivered;
  }

  uint64_t RTCDataChannel::GetBufferedAmount() {
    return _bufferedAmount;
  }

  std::string RTCDataChannel::GetBinaryType() {
    return _deliversBlobs ? "blob" : "arraybuffer";
  }

  void RTCDataChannel::SetBinaryType(const std::string &binaryType) {
    // spec: an enum attribute ignores values it doesn't have
    if (binaryType == "blob" || binaryType == "arraybuffer") {
      _deliversBlobs = binaryType == "blob";
    }
  }

  uint64_t RTCDataChannel::GetBufferedAmountLowThreshold() {
    return _bufferedAmountLowThreshold;
  }

  void RTCDataChannel::SetBufferedAmountLowThreshold(uint64_t threshold) {
    _bufferedAmountLowThreshold = threshold;
  }

  RTCDataChannel::DroppedToThreshold RTCDataChannel::DecreaseBufferedAmount(uint64_t sent) {
    if (_connectionClosed) {
      return false;
    }
    auto decrease = [sent](uint64_t value) { return value > sent ? value - sent : 0; };
    uint64_t amount = _bufferedAmount.load();
    uint64_t decreased = decrease(amount);
    while (!_bufferedAmount.compare_exchange_weak(amount, decreased)) {
      decreased = decrease(amount);
    }

    auto threshold = _bufferedAmountLowThreshold.load();
    return amount > threshold && decreased <= threshold;
  }

  namespace {

    RTCException sendQueueFullError() {
      return {webrtc::RTCErrorType::RESOURCE_EXHAUSTED, "The send queue of the RTCDataChannel is full"};
    }

  } // namespace

  RTCDataChannel::IsOnlyQueuedMessage RTCDataChannel::Send(std::string_view data, bool binary) {
    if (GetReadyState() != DataState::kOpen) {
      throw RTCException(webrtc::RTCErrorType::INVALID_STATE, "RTCDataChannel.readyState is not 'open'");
    }

    auto getter = _maxMessageSizeGetter.Get();
    auto maxMessageSize = getter ? getter() : std::nullopt;
    if (maxMessageSize && static_cast<double>(data.size()) > *maxMessageSize) {
      throw pybind11::type_error("The message is larger than the maxMessageSize of the SCTP transport");
    }

    // libwebrtc: it closes the channel with an error once its queue is full, so the send fails first
    if (_bufferedAmount + data.size() > webrtc::DataChannelInterface::MaxSendQueueSize()) {
      throw sendQueueFullError();
    }
    const bool isOnlyQueued = _bufferedAmount.fetch_add(data.size()) == 0;
    webrtc::DataBuffer buffer(webrtc::CopyOnWriteBuffer(data.data(), data.size()), binary);
    {
      const std::scoped_lock lock(_closeMutex);
      const bool announcedNotOpened = _lastState == DataState::kConnecting;
      if (announcedNotOpened) {
        _heldUntilOpen.push_back(std::move(buffer));
        return isOnlyQueued;
      }
    }
    SendNow(std::move(buffer));
    return isOnlyQueued;
  }

  void RTCDataChannel::SendNow(webrtc::DataBuffer buffer) {
    bool post = false;
    {
      const std::scoped_lock lock(_outgoingMutex);
      post = _outgoing.empty();
      _outgoing.push_back(std::move(buffer));
    }
    if (post) {
      _factory->workerThread()->PostTask([weak = weak_from_this()]() {
        if (auto self = weak.lock()) {
          AssertRunsOn(self->_factory->workerThread());
          self->SendOutgoingInOneTask();
        }
      });
    }
  }

  void RTCDataChannel::SendOutgoingInOneTask() {
    std::vector<webrtc::DataBuffer> outgoing;
    {
      const std::scoped_lock lock(_outgoingMutex);
      outgoing.swap(_outgoing);
    }
    for (const auto &buffer : outgoing) {
      _channel->Send(buffer);
    }
  }

  void RTCDataChannel::SetStateLocked(DataState state) {
    _lastState = state;
    if (state == DataState::kConnecting) {
      return;
    }
    for (auto &buffer : std::exchange(_heldUntilOpen, {})) {
      if (state == DataState::kOpen) {
        SendNow(std::move(buffer));
      }
    }
    if (std::exchange(_closeOnceOpen, false) && state == DataState::kOpen) {
      // race: posted behind the task that sends what was held
      _factory->workerThread()->PostTask([channel = _channel]() { channel->Close(); });
    }
  }

  void RTCDataChannel::Close() {
    // race: read before locking, as it waits for the network thread, which may be waiting for the lock
    auto current = _channel->state();
    {
      const std::scoped_lock lock(_closeMutex);
      auto state = _surfacedState.ShownOr(current);
      if (state == DataState::kClosing || state == DataState::kClosed) {
        return;
      }
      _closeRequested = true;
      _surfacedState.Show(DataState::kClosing);
      if (!_heldUntilOpen.empty()) {
        _closeOnceOpen = true;
        return;
      }
    }
    _channel->Close();
  }

} // namespace python_webrtc
