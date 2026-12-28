//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "peer_connection_factory.h"
#include "../codecs/video_codec_factories.h"
#include "../exceptions.h"
#include "../media/playout_audio_device.h"
#include "../utils/dispatcher.h"
#include "../utils/fork.h"
#include "../utils/gil.h"
#include "../utils/libwebrtc_thread.h"
#include "../utils/network_socket_server.h"
#include "../utils/port_allocator.h"
#include "../utils/task_queue_factory.h"

#include <api/audio_codecs/builtin_audio_decoder_factory.h>
#include <api/audio_codecs/builtin_audio_encoder_factory.h>
#include <api/create_modular_peer_connection_factory.h>
#include <api/enable_media.h>
#include <api/environment/environment_factory.h>
#include <api/make_ref_counted.h>
#include <pc/srtp_session.h>
#include <rtc_base/buffer.h>
#include <rtc_base/network.h>
#include <rtc_base/ssl_adapter.h>
#include <rtc_base/ssl_stream_adapter.h>

#include <stdexcept>
#include <string>
#include <thread>

#ifndef _WIN32
#include <pthread.h>
#endif

namespace python_webrtc {

  std::weak_ptr<PeerConnectionFactory> PeerConnectionFactory::_default{};
  std::mutex PeerConnectionFactory::_mutex{};
  bool PeerConnectionFactory::_sslInitialized{false};
  FieldTrials PeerConnectionFactory::_trials{};
  bool PeerConnectionFactory::_loopbackAllowed{false};
  bool PeerConnectionFactory::_started{false};

  namespace {
    std::unique_ptr<webrtc::Thread> Started(std::unique_ptr<webrtc::Thread> thread, const char *name) {
      if (!thread || !thread->SetName(name, nullptr) || !thread->Start()) {
        throw RTCException(webrtc::RTCErrorType::INTERNAL_ERROR, std::string("Failed to start ") + name);
      }
      return thread;
    }

    // libwebrtc: libsrtp repeats its self-tests (~1 ms) once its last session is gone, so one is leaked
    class LibsrtpKeeper {
    public:
      LibsrtpKeeper() = default;
      ~LibsrtpKeeper() { Join(); }
      LibsrtpKeeper(const LibsrtpKeeper &) = delete;
      LibsrtpKeeper &operator=(const LibsrtpKeeper &) = delete;
      LibsrtpKeeper(LibsrtpKeeper &&) = delete;
      LibsrtpKeeper &operator=(LibsrtpKeeper &&) = delete;

      void Start() {
        if (!_started) {
          _started = true;
          _thread = std::thread([]() {
            constexpr size_t kKeyAndSalt = 30;
            const webrtc::ZeroOnFreeBuffer<uint8_t> key(kKeyAndSalt);
            (void)(new webrtc::SrtpSession())->SetSend(webrtc::kSrtpAes128CmSha1_80, key, {});
          });
        }
      }

      void Join() {
        if (_thread.joinable()) {
          _thread.join();
        }
      }

    private:
      bool _started = false;
      std::thread _thread;
    };

    LibsrtpKeeper &LibsrtpLocked() {
      static LibsrtpKeeper keeper;
      return keeper;
    }
  } // namespace

  // libwebrtc: its CreatePeerConnectionFactory adds an event log, which holds every packet, and audio processing
  webrtc::PeerConnectionFactoryDependencies PeerConnectionFactory::Dependencies() {
    webrtc::PeerConnectionFactoryDependencies dependencies;
    dependencies.network_thread = _workerThread.get();
    dependencies.worker_thread = _workerThread.get();
    dependencies.signaling_thread = _signalingThread.get();
    dependencies.env = webrtc::CreateEnvironment(_fieldTrials.CreateCopy(), CreateTaskQueueFactory());
    dependencies.socket_factory = _workerThread->socketserver();
    dependencies.adm = _audioDeviceModule;
    dependencies.audio_encoder_factory = webrtc::CreateBuiltinAudioEncoderFactory();
    dependencies.audio_decoder_factory = webrtc::CreateBuiltinAudioDecoderFactory();
    dependencies.video_encoder_factory = CreateVideoEncoderFactory();
    dependencies.video_decoder_factory = CreateVideoDecoderFactory();
    webrtc::EnableMedia(dependencies);
    return dependencies;
  }

  std::unique_ptr<webrtc::PortAllocator>
  PeerConnectionFactory::CreatePortAllocator(const webrtc::PeerConnectionInterface::RTCConfiguration &configuration,
                                             bool tcpListen) {
    auto allocator =
        python_webrtc::CreatePortAllocator(webrtc::CreateEnvironment(_fieldTrials.CreateCopy()), _networkManager,
                                           _packetSocketFactory, workerThread(), tcpListen);
    // libwebrtc: the setup its own factory gives an allocator
    allocator->SetPortRange(configuration.port_allocator_config.min_port, configuration.port_allocator_config.max_port);
    allocator->set_flags(configuration.port_allocator_config.flags);
    return allocator;
  }

  PeerConnectionFactory::PeerConnectionFactory()
      : _fieldTrials(_trials), _networkIgnoreMask(_loopbackAllowed ? 0 : webrtc::kDefaultNetworkIgnoreMask) {
    const bool userChoosesReceiveBuffer = _fieldTrials.Contains("WebRTC-SetSocketReceiveBuffer");
    const int receiveBuffer = userChoosesReceiveBuffer ? 0 : NetworkSocketServer::kReceiveBuffer;
    const bool siblings = !_fieldTrials.IsDisabled(NetworkSocketServer::kSiblingsTrial);
    _workerThread =
        Started(std::make_unique<webrtc::Thread>(std::make_unique<NetworkSocketServer>(receiveBuffer, siblings)),
                "wrtc-network");
    _signalingThread = Started(webrtc::Thread::Create(), "wrtc-signaling");
    _workerThread->PostTask(&TagNativeThread);
    _signalingThread->PostTask(&TagNativeThread);

    _audioDeviceModule = webrtc::make_ref_counted<PlayoutAudioDevice>();
    auto *sockets = _workerThread->socketserver();
    _networkManager =
        std::make_unique<webrtc::BasicNetworkManager>(webrtc::CreateEnvironment(_fieldTrials.CreateCopy()), sockets);
    _packetSocketFactory = std::make_shared<webrtc::BasicPacketSocketFactory>(sockets);
    // libwebrtc: it enumerates the interfaces again once nothing updates them, so this never stops
    _workerThread->PostTask([networks = _networkManager.get()]() { networks->StartUpdating(); });

    _factory = webrtc::CreateModularPeerConnectionFactory(Dependencies());
    if (!_factory) {
      BlockingCallOn(_workerThread, [this]() {
        _audioDeviceModule = nullptr;
        _packetSocketFactory = nullptr;
        _networkManager->StopUpdating();
        _networkManager = nullptr;
      });
      throw RTCException(webrtc::RTCErrorType::INTERNAL_ERROR, "Failed to create the peer connection factory");
    }

    webrtc::PeerConnectionFactoryInterface::Options options;
    options.network_ignore_mask = _networkIgnoreMask;
    _factory->SetOptions(options);
  }

  PeerConnectionFactory::~PeerConnectionFactory() {
    _factory = nullptr;

    BlockingCallOn(_workerThread, [this]() {
      this->_audioDeviceModule = nullptr;
      _packetSocketFactory = nullptr;
      _networkManager->StopUpdating();
      _networkManager = nullptr;
    });

    _workerThread->Stop();
    _signalingThread->Stop();

    _workerThread = nullptr;
    _signalingThread = nullptr;
  }

  std::shared_ptr<PeerConnectionFactory> PeerConnectionFactory::CreateLocked() {
#ifdef __APPLE__
    // os: libwebrtc runs its task queues on libdispatch, which crashes in the child of a fork
    if (Forks().load() > 0) {
      throw std::runtime_error(
          "python-webrtc can't be used in the child of a fork on macOS (libdispatch doesn't support "
          "it): use the spawn start method of multiprocessing");
    }
#endif
    InitializeSSL();
    LibsrtpLocked().Start();
    _started = true;
    return NativeObject::Create();
  }

  void PeerConnectionFactory::SetFieldTrials(const std::string &trials) {
    const std::scoped_lock lock(_mutex);
    ThrowIfStarted("Field trials");
    const auto parsed = FieldTrials::TryParse(trials);
    if (!parsed) {
      throw std::invalid_argument("Invalid field trials: '" + trials + "'");
    }
    _trials = *parsed;
  }

  void PeerConnectionFactory::AllowLoopback() {
    const std::scoped_lock lock(_mutex);
    ThrowIfStarted("Loopback");
    _loopbackAllowed = true;
  }

  void PeerConnectionFactory::ThrowIfStarted(const std::string &what) {
    if (_started) {
      throw RTCException(webrtc::RTCErrorType::INVALID_STATE,
                         what + " can't change once the first RTCPeerConnection or RTCIceTransport is created");
    }
  }

  std::shared_ptr<PeerConnectionFactory> PeerConnectionFactory::GetOrCreateDefault() {
    const std::scoped_lock lock(_mutex);
    auto factory = _default.lock();
    if (!factory) {
      factory = CreateLocked();
      _default = factory;
    }
    return factory;
  }

  void PeerConnectionFactory::InitializeSSL() {
    if (!_sslInitialized) {
      if (!webrtc::InitializeSSL()) {
        throw RTCException(webrtc::RTCErrorType::INTERNAL_ERROR, "Failed to initialize SSL");
      }
      _sslInitialized = true;
    }
  }

  void PeerConnectionFactory::Dispose() {
    const std::scoped_lock lock(_mutex);
    if (Alive() > 0) {
      throw RTCException(webrtc::RTCErrorType::INVALID_STATE, "Failed to dispose: peer connection factories are alive");
    }
    if (_sslInitialized) {
      webrtc::CleanupSSL();
      _sslInitialized = false;
    }
  }

  void PeerConnectionFactory::Init(pybind11::module &m) {
    {
      const std::scoped_lock lock(_mutex);
      InitializeSSL();
    }

#ifndef _WIN32
    // os: threads don't survive a fork, so the child forgets the factories; this also runs before every exec
    pthread_atfork(
        []() RTC_EXCLUSIVE_LOCK_FUNCTION(_mutex, Dispatcher::QueueMutex()) {
          _mutex.lock();
          // race: joined, or the child may inherit libsrtp's lock held
          LibsrtpLocked().Join();
          Dispatcher::LockForFork();
        },
        []() RTC_UNLOCK_FUNCTION(_mutex, Dispatcher::QueueMutex()) {
          Dispatcher::UnlockAfterFork();
          _mutex.unlock();
        },
        []() RTC_UNLOCK_FUNCTION(_mutex, Dispatcher::QueueMutex()) {
          Forks()++;
          _default.reset();
          Dispatcher::UnlockInForkedChild();
          _mutex.unlock();
        });
#endif

    pybind11::class_<PeerConnectionFactory, std::shared_ptr<PeerConnectionFactory>>(m, "PeerConnectionFactory")
        .def_property_readonly("_id", &PeerConnectionFactory::Id)
        .def_static("getOrCreateDefault", &PeerConnectionFactory::GetOrCreateDefault, nogil())
        .def_static("dispose", &PeerConnectionFactory::Dispose, nogil());

    m.def("_alive_factories", &PeerConnectionFactory::Alive);
    m.def("_set_field_trials", &PeerConnectionFactory::SetFieldTrials, nogil(), pybind11::arg("trials"));
    m.def("_allow_loopback", &PeerConnectionFactory::AllowLoopback, nogil());
  }

} // namespace python_webrtc
