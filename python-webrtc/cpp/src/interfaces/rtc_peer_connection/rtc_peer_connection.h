//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#ifndef PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_RTC_PEER_CONNECTION_H_
#define PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_RTC_PEER_CONNECTION_H_

#include <atomic>
#include <functional>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <type_traits>
#include <unordered_map>
#include <utility>
#include <variant>
#include <vector>

#include <api/peer_connection_interface.h>
#include <api/scoped_refptr.h>
#include <rtc_base/thread_annotations.h>

#include <pybind11/pybind11.h>

#include "../../exceptions.h"
#include "../../models/python_webrtc/rtc_configuration.h"
#include "../../models/python_webrtc/rtc_session_description.h"
#include "../../utils/binding.h"
#include "../../utils/completion.h"
#include "../../utils/held_events.h"
#include "../../utils/mailbox.h"
#include "../../utils/native_object.h"
#include "../../utils/surfaced.h"

#include "../media_stream.h"
#include "../media_stream_track.h"
#include "../rtc_data_channel.h"
#include "../rtc_rtp_sender.h"
#include "../rtc_rtp_transceiver.h"
#include "../rtc_sctp_transport.h"
#include "../transceiver_state.h"
#include "connection_wrappers.h"
#include "description_views.h"
#include "remote_end_of_candidates.h"
#include "remote_stream_changes.h"
#include "sdp.h"

namespace webrtc {
  struct PeerConnectionDependencies;
}

namespace python_webrtc {

  class PeerConnectionFactory;

  // spec: an operation never settles once its connection closed; here it fails, as its caller would wait forever
  class RTCPeerConnection : public webrtc::PeerConnectionObserver,
                            public NativeObject<RTCPeerConnection>,
                            public Emitter<RTCPeerConnection> {
  public:
    static constexpr const char *kName = "RTCPeerConnection";

    using SignalingState = webrtc::PeerConnectionInterface::SignalingState;
    using IceConnectionState = webrtc::PeerConnectionInterface::IceConnectionState;
    using IceGatheringState = webrtc::PeerConnectionInterface::IceGatheringState;
    using PeerConnectionState = webrtc::PeerConnectionInterface::PeerConnectionState;

    explicit RTCPeerConnection(const std::optional<ConfigurationInit> &init);

    static void Init(pybind11::module &m);

    ~RTCPeerConnection() override;

    RTCPeerConnection(const RTCPeerConnection &) = delete;
    RTCPeerConnection &operator=(const RTCPeerConnection &) = delete;

    void CreateOffer(std::shared_ptr<Mailbox> mailbox, uint64_t token, bool iceRestart);

    void CreateAnswer(std::shared_ptr<Mailbox> mailbox, uint64_t token);

    void PacketizeSFrameVideoRaw(webrtc::SessionDescriptionInterface &description);

    void SaveCreatedDescription(const RTCSessionDescriptionInit &description);

    void SetLocalDescription(std::shared_ptr<Mailbox> mailbox, uint64_t token,
                             const std::optional<RTCSessionDescriptionInit> &init);

    void SetRemoteDescription(std::shared_ptr<Mailbox> mailbox, uint64_t token, const RTCSessionDescriptionInit &init);

    void AddIceCandidate(std::shared_ptr<Mailbox> mailbox, uint64_t token, const std::string &candidate,
                         CandidateSection section);

    std::shared_ptr<RTCRtpSender> AddTrack(MediaStreamTrack &mediaStreamTrack,
                                           std::optional<std::reference_wrapper<MediaStream>> mediaStream);

    std::shared_ptr<RTCRtpSender> AddTrack(MediaStreamTrack &mediaStreamTrack,
                                           const std::vector<MediaStream *> &mediaStreams);

    void RemoveTrack(RTCRtpSender &sender);

    std::shared_ptr<RTCRtpTransceiver>
    AddTransceiver(webrtc::MediaType kind, std::optional<std::reference_wrapper<webrtc::RtpTransceiverInit>> &init);

    std::shared_ptr<RTCRtpTransceiver>
    AddTransceiver(MediaStreamTrack &track, std::optional<std::reference_wrapper<webrtc::RtpTransceiverInit>> &init);

    std::vector<std::shared_ptr<RTCRtpTransceiver>> GetTransceivers();

    std::vector<std::shared_ptr<RTCRtpSender>> GetSenders();

    std::vector<std::shared_ptr<RTCRtpReceiver>> GetReceivers();

    std::shared_ptr<RTCDataChannel> CreateDataChannel(const std::string &label, bool ordered,
                                                      std::optional<int> maxPacketLifeTime,
                                                      std::optional<int> maxRetransmits, const std::string &protocol,
                                                      bool negotiated, std::optional<int> id,
                                                      webrtc::Priority priority);

    std::optional<std::shared_ptr<RTCSctpTransport>> GetSctp();

    void GetStats(std::shared_ptr<Mailbox> mailbox, uint64_t token);

    void RestartIce();

    ConfigurationInit GetConfiguration();

    void SetConfiguration(const ConfigurationInit &init);

    UnboundMailboxId Close();

    PeerConnectionState GetConnectionState();

    SignalingState GetSignalingState();

    IceConnectionState GetIceConnectionState();

    IceGatheringState GetIceGatheringState();

    std::shared_ptr<RTCSessionDescription> GetLocalDescription();

    std::shared_ptr<RTCSessionDescription> GetRemoteDescription();

    std::shared_ptr<RTCSessionDescription> GetCurrentLocalDescription();

    std::shared_ptr<RTCSessionDescription> GetCurrentRemoteDescription();

    std::shared_ptr<RTCSessionDescription> GetPendingLocalDescription();

    std::shared_ptr<RTCSessionDescription> GetPendingRemoteDescription();

    std::optional<bool> GetCanTrickleIceCandidates();

    [[nodiscard]] bool HasRemoteDescription() const;

    bool ShouldFireNegotiationNeededEvent(uint32_t eventId);

    void SurfaceSignalingState(SignalingState state);

    void SurfaceIceConnectionState(IceConnectionState state);

    void SurfaceIceGatheringState(IceGatheringState state);

    void SurfaceConnectionState(PeerConnectionState state);

    void ShowDescriptionsOf(std::optional<uint64_t> eventSnapshot);

    // spec: a gathered candidate joins the description in the task that fires its event
    void OutdateDescriptions();

    void ExpireParameters();

    static std::optional<std::shared_ptr<RTCPeerConnection>> ConnectionOf(RTCRtpSender &sender);

    bool IsClosed();

    TransceiverState
    ShownTransceiver(RTCRtpSender &sender,
                     const webrtc::scoped_refptr<webrtc::RtpTransceiverInterface> &transceiver = nullptr);

    void ShowStopping(const RTCRtpSender &sender);

    // libwebrtc: it reports no codecs for an inactive sender or receiver, and lists remote ones it doesn't know
    std::vector<webrtc::RtpCodecParameters>
    NegotiatedCodecs(const webrtc::scoped_refptr<webrtc::RtpSenderInterface> &sender);

    std::vector<webrtc::RtpCodecParameters>
    NegotiatedCodecs(const webrtc::scoped_refptr<webrtc::RtpReceiverInterface> &receiver);

    std::vector<webrtc::RtpExtension>
    NegotiatedHeaderExtensions(const webrtc::scoped_refptr<webrtc::RtpReceiverInterface> &receiver);

    void CollectStats(const webrtc::scoped_refptr<webrtc::RtpSenderInterface> &sender, Completion completion);

    void CollectStats(const webrtc::scoped_refptr<webrtc::RtpReceiverInterface> &receiver, Completion completion);

    // libwebrtc: it calls its observer on the signaling thread
    void OnSignalingChange(SignalingState newState) override RTC_RUN_ON(_factory->signalingThread());

    void OnIceConnectionChange(IceConnectionState newState) override;

    void OnStandardizedIceConnectionChange(IceConnectionState newState) override;

    void OnConnectionChange(PeerConnectionState newState) override RTC_RUN_ON(_factory->signalingThread());

    void OnIceGatheringChange(IceGatheringState newState) override RTC_RUN_ON(_factory->signalingThread());

    void OnIceCandidate(const webrtc::IceCandidateInterface *candidate) override
        RTC_RUN_ON(_factory->signalingThread());

    void OnIceCandidateError(const std::string &address, int port, const std::string &url, int errorCode,
                             const std::string &errorText) override RTC_RUN_ON(_factory->signalingThread());

    void OnRenegotiationNeeded() override;

    void OnNegotiationNeededEvent(uint32_t eventId) override RTC_RUN_ON(_factory->signalingThread());

    void OnDataChannel(webrtc::scoped_refptr<webrtc::DataChannelInterface> dataChannel) override
        RTC_RUN_ON(_factory->signalingThread());

    void OnAddStream(webrtc::scoped_refptr<webrtc::MediaStreamInterface> stream) override;

    void OnRemoveStream(webrtc::scoped_refptr<webrtc::MediaStreamInterface> stream) override;

    void OnAddTrack(webrtc::scoped_refptr<webrtc::RtpReceiverInterface> receiver,
                    const std::vector<webrtc::scoped_refptr<webrtc::MediaStreamInterface>> &streams) override;

    void OnTrack(webrtc::scoped_refptr<webrtc::RtpTransceiverInterface> transceiver) override
        RTC_RUN_ON(_factory->signalingThread());

    void OnIceSelectedCandidatePairChanged(const webrtc::CandidatePairChangeEvent &event) override
        RTC_RUN_ON(_factory->signalingThread());

    void OnRemoveTrack(webrtc::scoped_refptr<webrtc::RtpReceiverInterface> receiver) override
        RTC_RUN_ON(_factory->signalingThread());

  private:
    friend class Testing;

    class HeldOperationEvents;

    static constexpr double kNoMaxMessageSize = std::numeric_limits<double>::quiet_NaN();

    struct SctpTransports {
      webrtc::scoped_refptr<webrtc::SctpTransportInterface> sctp;
      webrtc::scoped_refptr<webrtc::DtlsTransportInterface> dtls;
    };

    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> connection();

    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> closedConnection();

    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> openOrClosedConnection();

    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> StatsConnectionOrFail(Completion &completion);

    template <typename T, typename U>
    std::shared_ptr<T> Wrap(webrtc::scoped_refptr<U> object);

    template <typename T, typename U>
    std::vector<std::shared_ptr<T>> SyncWithCurrent(const std::vector<webrtc::scoped_refptr<U>> &objects);

    template <typename T, typename U>
    std::vector<std::shared_ptr<T>> WrapWithoutKeeping(const std::vector<webrtc::scoped_refptr<U>> &objects);

    void Adopt(const std::shared_ptr<RTCRtpSender> &sender);

    void Adopt(const std::shared_ptr<RTCRtpReceiver> &receiver);

    void Adopt(const std::shared_ptr<RTCRtpTransceiver> &transceiver);

    void Adopt(const std::shared_ptr<RTCDataChannel> &channel);

    void ForgetChannel(webrtc::DataChannelInterface *channel);

    void Adopt(const std::shared_ptr<RTCSctpTransport> &sctp);

    void Adopt(const std::shared_ptr<RTCDtlsTransport> &dtls);

    template <typename T>
    std::vector<webrtc::RtpCodecParameters> NegotiatedCodecsOf(const webrtc::scoped_refptr<T> &endpoint);

    std::optional<double> MaxMessageSizeOf(const webrtc::SctpTransportInterface *transport,
                                           std::optional<double> &lastKnown);

    void UpdateMaxMessageSize(const SctpTransports &sctp) RTC_RUN_ON(_factory->signalingThread());

    std::shared_ptr<RTCRtpTransceiver>
    AddedTransceiver(webrtc::RTCErrorOr<webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>> result);

    using DescriptionCallback = std::function<void(webrtc::RTCError)>;

    void SetImplicitDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                const std::optional<RTCSessionDescriptionInit> &init, SignalingState state,
                                const Completion &completion) RTC_RUN_ON(_factory->signalingThread());

    // libwebrtc: it makes only final answers itself
    void SetImplicitAnswer(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc, webrtc::SdpType type,
                           DescriptionCallback complete, const Completion &completion)
        RTC_RUN_ON(_factory->signalingThread());

    void CreateAndSetDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc, webrtc::SdpType type,
                                 DescriptionCallback complete, const Completion &completion)
        RTC_RUN_ON(_factory->signalingThread());

    using ParsedDescription = ParsedOrError<webrtc::SessionDescriptionInterface>;
    using ParsedCandidate = ParsedOrError<webrtc::IceCandidate>;

    struct LocalDescriptionRequest {
      std::optional<RTCSessionDescriptionInit> init;
      ParsedDescription parsed;
      bool fingerprintChanged = false;
    };

    void ApplyLocalDescription(Completion completion, LocalDescriptionRequest request)
        RTC_RUN_ON(_factory->signalingThread());

    struct RemoteDescriptionRequest {
      webrtc::SdpType type;
      ParsedDescription parsed;
      Completion completion;
    };

    void ApplyRemoteDescription(std::shared_ptr<RemoteDescriptionRequest> request)
        RTC_RUN_ON(_factory->signalingThread());

    void SetRemoteDescriptionOn(webrtc::PeerConnectionInterface &pc, RemoteDescriptionRequest &request,
                                DescriptionCallback complete) RTC_RUN_ON(_factory->signalingThread());

    void ApplyIceCandidate(const Completion &completion, std::optional<ParsedCandidate> parsed,
                           const CandidateSection &section) RTC_RUN_ON(_factory->signalingThread());

    void AddParsedCandidate(webrtc::PeerConnectionInterface &pc, std::unique_ptr<webrtc::IceCandidate> candidate,
                            const Completion &completion) RTC_RUN_ON(_factory->signalingThread());

    std::shared_ptr<HeldOperationEvents> HoldEvents(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                                    DescriptionKind kind);

    DescriptionCallback FinishThenRelease(DescriptionKind kind, Completion completion,
                                          std::shared_ptr<HeldOperationEvents> held);

    void FinishDescription(DescriptionKind kind, const Completion &completion, webrtc::RTCError error)
        RTC_RUN_ON(_factory->signalingThread());

    void OnDescriptionApplied(DescriptionKind kind, const Completion &completion)
        RTC_RUN_ON(_factory->signalingThread());

    std::shared_ptr<RTCSessionDescription> GetDescription(DescriptionKind kind);

    DescriptionViews::View ReadDescription(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc,
                                           DescriptionKind kind) RTC_RUN_ON(_factory->signalingThread());

    uint64_t SnapshotDescriptions() RTC_RUN_ON(_factory->signalingThread());

    SctpTransports SctpTransportsOf(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc);

    std::vector<std::shared_ptr<RTCIceTransport>> WrappedIceTransports();

    std::shared_ptr<RTCIceTransport> IceTransportByMid(const std::string &mid) RTC_RUN_ON(_factory->signalingThread());

    std::vector<std::shared_ptr<RTCIceTransport>> WrapTransports(const SctpTransports &sctp)
        RTC_RUN_ON(_factory->signalingThread());

    std::vector<std::weak_ptr<RTCDtlsTransport>>
    ReplaceTransportsAtLastStable(const std::vector<std::shared_ptr<RTCDtlsTransport>> &current)
        RTC_RUN_ON(_factory->signalingThread());

    void UnbindTransports(const webrtc::scoped_refptr<webrtc::PeerConnectionInterface> &pc);

    template <typename T, typename State>
    void EmitTransportState(const std::shared_ptr<T> &transport, State previous, State state)
        RTC_RUN_ON(_factory->workerThread());

    template <typename T, typename State>
    static bool EmitTransportStateOf(const std::weak_ptr<RTCPeerConnection> &connection,
                                     const std::weak_ptr<T> &transport, State previous, State state);

    struct TransportStateChange {
      std::variant<std::monostate, std::shared_ptr<RTCIceTransport>, std::shared_ptr<RTCDtlsTransport>> transport;
      std::variant<std::monostate, webrtc::IceTransportState, webrtc::DtlsTransportState> state;
      bool dispatch = false;
      std::optional<IceConnectionState> iceConnectionState;
      std::optional<PeerConnectionState> connectionState;
    };

    void EmitTransportStateChange(TransportStateChange change);

    void EmitIceConnectionState() RTC_RUN_ON(_factory->workerThread());

    void DeliverOnSignalingThread(std::function<void()> deliver);

    std::optional<IceConnectionState> UpdateIceConnectionState(bool bound);

    void MarkIceRolesKnown() RTC_RUN_ON(_factory->signalingThread());

    void RecordRemoteCandidate(const IceCandidateInit &candidate) RTC_RUN_ON(_factory->signalingThread());

    void RecordRemoteDescriptionCandidates() RTC_RUN_ON(_factory->signalingThread());

    void RecordIceParameters(const std::map<std::string, std::shared_ptr<RTCIceTransport>> &iceTransportsByMid);

    void RecordIceParametersAfterRollback();

    template <typename... Args>
    void EmitGathering(const char *name, const Args &...args);

    void EmitTrack(const webrtc::scoped_refptr<webrtc::RtpTransceiverInterface> &transceiver);

    void FireRemoteStreamChanges() RTC_RUN_ON(_factory->signalingThread());

    void EmitDeferredSignaling(std::optional<uint64_t> snapshot) RTC_RUN_ON(_factory->signalingThread());

    std::shared_ptr<PeerConnectionFactory> _factory;

    std::mutex _connectionMutex;
    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> _openConnection RTC_GUARDED_BY(_connectionMutex);
    webrtc::scoped_refptr<webrtc::PeerConnectionInterface> _closedConnection RTC_GUARDED_BY(_connectionMutex);
    // spec: close() leaves the gathering state as it was
    IceGatheringState _closedIceGatheringState RTC_GUARDED_BY(_connectionMutex) = IceGatheringState::kIceGatheringNew;
    ConfigurationInit _configuration RTC_GUARDED_BY(_connectionMutex);

    std::mutex _createdMutex;
    std::string _lastCreatedOffer RTC_GUARDED_BY(_createdMutex);
    std::string _lastCreatedAnswer RTC_GUARDED_BY(_createdMutex);

    Surfaced<SignalingState> _surfacedSignalingState;
    Surfaced<IceConnectionState> _surfacedIceConnectionState;
    Surfaced<IceGatheringState> _surfacedIceGatheringState;
    Surfaced<PeerConnectionState> _surfacedConnectionState;
    std::atomic<SignalingState> _signalingStateReadWithoutWaiting{SignalingState::kStable};
    IceGatheringState
        _lastIceGatheringState RTC_GUARDED_BY(_factory->signalingThread()) = IceGatheringState::kIceGatheringNew;
    std::mutex _connectionStatesMutex;
    IceConnectionState
        _lastIceConnectionState RTC_GUARDED_BY(_connectionStatesMutex) = IceConnectionState::kIceConnectionNew;
    PeerConnectionState _lastConnectionState RTC_GUARDED_BY(_connectionStatesMutex) = PeerConnectionState::kNew;

    DescriptionViews _descriptionViews;

    std::atomic<double> _maxMessageSizeForSend{kNoMaxMessageSize};

    std::atomic<bool> _remoteDescribed{false};
    RemoteEndOfCandidates _remoteEndOfCandidates;

    HeldEvents _heldGathering;
    HeldEvents _heldTransportStates;

    bool _deferSignaling RTC_GUARDED_BY(_factory->signalingThread()) = false;
    std::optional<SignalingState> _deferredSignaling RTC_GUARDED_BY(_factory->signalingThread());
    std::vector<webrtc::scoped_refptr<webrtc::RtpTransceiverInterface>>
        _deferredTracks RTC_GUARDED_BY(_factory->signalingThread());

    RemoteStreamChanges _remoteStreamChanges RTC_GUARDED_BY(_factory->signalingThread());

    ConnectionWrappers _wrappers;
    std::vector<std::weak_ptr<RTCDtlsTransport>> _transportsAtLastStable RTC_GUARDED_BY(_factory->signalingThread());
  };

} // namespace python_webrtc

#endif // PYTHON_WEBRTC_INTERFACES_RTC_PEER_CONNECTION_RTC_PEER_CONNECTION_H_
