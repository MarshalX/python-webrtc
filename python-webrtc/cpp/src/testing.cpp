//
// Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
//
// Use of this source code is governed by a BSD-style license
// that can be found in the LICENSE.md file in the root of the project.
//

#include "testing.h"

#include "exceptions.h"
#include "interfaces/peer_connection_factory.h"
#include "interfaces/registry.h"
#include "interfaces/rtc_peer_connection/rtc_peer_connection.h"
#include "media/sframe_transform.h"
#include "utils/binding.h"
#include "utils/completion.h"
#include "utils/dispatcher.h"
#include "utils/fork.h"
#include "utils/gil.h"
#include "utils/libwebrtc_thread.h"
#include "utils/mailbox.h"
#include "utils/native_object.h"
#include "utils/network_socket_server.h"
#include "utils/parking.h"
#include "utils/pybind11_locks.h"
#include "utils/task_queue_factory.h"

#include <atomic>
#include <cstdint>
#include <functional>
#include <future>
#include <memory>
#include <mutex>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <api/make_ref_counted.h>
#include <api/ref_count.h>
#include <api/scoped_refptr.h>
#include <rtc_base/socket.h>
#include <rtc_base/thread.h>

#include <pybind11/stl.h>

namespace python_webrtc {

  namespace {

    struct GuardedTask {
      std::function<void()> run;
      std::shared_ptr<std::atomic<int>> ran;
    };

    class Counted : public NativeObject<Counted> {
    public:
      static constexpr const char *kName = "Counted";

      Counted() = default;

      GuardedTask Guarded() const {
        auto ran = std::make_shared<std::atomic<int>>(0);
        return {.run = Guard([ran]() { (*ran)++; }), .ran = ran};
      }
    };

    class Leaf : public NativeObject<Leaf> {
    public:
      static constexpr const char *kName = "Leaf";
      static constexpr bool kLeaf = true;

      Leaf() = default;
    };

    class LeafOwningCounted : public NativeObject<LeafOwningCounted> {
    public:
      static constexpr const char *kName = "LeafOwningCounted";
      static constexpr bool kLeaf = true;

      LeafOwningCounted() = default;

    private:
      const std::shared_ptr<Counted> _counted = Counted::Create();
    };

    struct BlockingOnDestruction {
      const std::unique_ptr<webrtc::Thread> thread = webrtc::Thread::Create();

      BlockingOnDestruction() { thread->Start(); }

      BlockingOnDestruction(const BlockingOnDestruction &) = delete;
      BlockingOnDestruction &operator=(const BlockingOnDestruction &) = delete;

      ~BlockingOnDestruction() {
        BlockingCallOn(thread, []() {});
      }
    };

    class LeafBlocking : public NativeObject<LeafBlocking> {
    public:
      static constexpr const char *kName = "LeafBlocking";
      static constexpr bool kLeaf = true;

      LeafBlocking() = default;

    private:
      const BlockingOnDestruction _blocking;
    };

    class Throwing : public NativeObject<Throwing> {
    public:
      static constexpr const char *kName = "Throwing";

      explicit Throwing(bool fail) {
        if (fail) {
          throw std::invalid_argument("The constructor failed");
        }
      }
    };

    class Identity : public webrtc::RefCountInterface {};

    struct IdentityHandle {
      webrtc::scoped_refptr<Identity> object = webrtc::make_ref_counted<Identity>();
    };

    class Registered : public NativeObject<Registered> {
    public:
      static constexpr const char *kName = "Registered";

      Registered(std::shared_ptr<PeerConnectionFactory> factory, webrtc::scoped_refptr<Identity> identity)
          : _createdOnSignalingThread(factory->signalingThread()->IsCurrent()), _factory(std::move(factory)),
            _identity(std::move(identity)) {}

      static Registry<Registered, Identity> &registry() {
        static ForkLocal<Registry<Registered, Identity>> registry;
        return registry.Get();
      }

      [[nodiscard]] bool CreatedOnSignalingThread() const { return _createdOnSignalingThread; }

    private:
      const bool _createdOnSignalingThread;
      std::shared_ptr<PeerConnectionFactory> _factory;
      webrtc::scoped_refptr<Identity> _identity;
    };

    class Emitting : public NativeObject<Emitting>, public Emitter<Emitting> {
    public:
      static constexpr const char *kName = "Emitting";

      Emitting() = default;

      void EmitValue(int64_t value) { Emit("value", value); }
    };

    struct Unconvertible {};

    const char *InternedForever(const std::string &name) {
      static auto *names = new std::set<std::string>();
      static auto *mutex = new std::mutex();
      const std::scoped_lock lock(*mutex);
      return names->insert(name).first->c_str();
    }

    struct QueueOwner {
      std::unique_ptr<webrtc::TaskQueueBase, webrtc::TaskQueueDeleter> queue;
      std::promise<void> *deleted;

      QueueOwner(std::unique_ptr<webrtc::TaskQueueBase, webrtc::TaskQueueDeleter> queue, std::promise<void> *deleted)
          : queue(std::move(queue)), deleted(deleted) {}

      QueueOwner(const QueueOwner &) = delete;
      QueueOwner &operator=(const QueueOwner &) = delete;

      ~QueueOwner() {
        queue = nullptr;
        deleted->set_value();
      }
    };

    void WaitForDispatcherToJoinTheThread() {
      Dispatcher::Idle();
    }

    bool DeleteQueueFromItsTask(bool byCaptures) {
      auto factory = CreateTaskQueueFactory();
      std::atomic<bool> laterTaskRan{false};
      std::promise<void> deleted;
      auto owner = std::make_unique<QueueOwner>(
          factory->CreateTaskQueue("wrtc-testing", webrtc::TaskQueueFactory::Priority::kNormal), &deleted);
      auto *queue = owner->queue.get();
      auto postLater = [&laterTaskRan]() {
        webrtc::TaskQueueBase::Current()->PostTask([&laterTaskRan]() { laterTaskRan = true; });
      };
      if (byCaptures) {
        queue->PostTask([postLater, owner = std::move(owner)]() { postLater(); });
      } else {
        queue->PostTask([postLater, &owner]() {
          postLater();
          owner = nullptr;
        });
      }
      deleted.get_future().wait();
      WaitForDispatcherToJoinTheThread();
      return laterTaskRan;
    }

    // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): mirrors post_from_threads(mailbox, threads, count)
    void PostFromThreads(Mailbox &mailbox, int threads, int count) {
      std::vector<std::thread> posting;
      posting.reserve(threads);
      for (int thread = 0; thread < threads; thread++) {
        posting.emplace_back([&mailbox, thread, count]() {
          for (int i = 0; i < count; i++) {
            mailbox.Post(Record{.name = "posted", .args = [thread, i]() { return pybind11::make_tuple(thread, i); }});
          }
        });
      }
      for (auto &thread : posting) {
        thread.join();
      }
    }

    void BindThreads(pybind11::module &testing) {
      testing.def("dispatcher_threads", &Dispatcher::Threads,
                  "The Dispatcher threads started by this process: at most one.");
      testing.def("dispatcher_idle", &Dispatcher::Idle, nogil(),
                  "Blocks until the Dispatcher has nothing queued nor running; returns at once if it never started.");
      testing.def("delete_queue_from_its_task", &DeleteQueueFromItsTask, nogil(), pybind11::arg("by_captures"),
                  "Deletes a task queue from its own task; whether a later task still ran.");
      testing.def("park", &Parking::Hold, pybind11::arg("name"),
                  "Holds a parking point: the next native thread reaching it blocks until release(name).");
      testing.def("release", &Parking::Release, pybind11::arg("name"), "Lets the threads parked at a point go on.");
      testing.def("parked", &Parking::Parked, nogil(), pybind11::arg("name"), pybind11::arg("timeout"),
                  "Whether a thread is parked at a point, waiting up to the timeout (in seconds) for one.");
      testing.def("hold_pybind11_locks", &pybind11_locks::HoldForGood,
                  "Takes the locks of pybind11 for good, as a thread that Python hung at exit may.");
      testing.def("alive_counts", &AliveCounts, nogil(),
                  "The objects alive of every NativeObject type by its name, in key order, zeros included.");

      testing.def(
          "flush",
          []() {
            const auto factory = PeerConnectionFactory::GetOrCreateDefault();
            BlockingCallOn(factory->signalingThread(), []() {});
            BlockingCallOn(factory->workerThread(), []() {});
            BlockingCallOn(factory->signalingThread(), []() {});
          },
          nogil(), "Returns once the signaling, worker and signaling threads ran what they queued.");
    }

    void BindObjects(pybind11::module &testing) {
      pybind11::class_<GuardedTask>(testing, "GuardedTask", "A task guarded by the life of the object that made it.")
          .def("__call__", [](const GuardedTask &task) { task.run(); })
          .def_property_readonly(
              "ran", [](const GuardedTask &task) { return task.ran->load(); }, "How many times the task ran.");
      pybind11::class_<Counted, std::shared_ptr<Counted>>(testing, "Counted",
                                                          "A NativeObject counted under 'Counted', made by Create.")
          .def(pybind11::init([]() { return Counted::Create(); }))
          .def_property_readonly("id", &Counted::Id, "The id of the object, never reused.")
          .def("guarded", &Counted::Guarded, "A task that counts its runs while the object is alive.");
      testing.def(
          "check_destroyed_off_dispatcher", []() { delete new Counted(); },
          "Destroys a NativeObject on the calling thread, which sanitizer builds abort on.");
      testing.def(
          "check_blocking_while_attached",
          []() {
            std::shared_ptr<PeerConnectionFactory> factory;
            {
              const gil_release release;
              factory = PeerConnectionFactory::GetOrCreateDefault();
            }
            BlockingCallOn(factory->signalingThread(), []() {});
          },
          "Blocks on a libwebrtc thread with the GIL held, which sanitizer builds abort on.");
      pybind11::class_<Leaf, std::shared_ptr<Leaf>>(testing, "Leaf",
                                                    "A leaf NativeObject counted under 'Leaf', made by Create.")
          .def(pybind11::init([]() { return Leaf::Create(); }));
      testing.def(
          "destroy_leaf_on_native_thread",
          []() {
            auto leaf = Leaf::Create();
            std::thread([&leaf]() { leaf = nullptr; }).join();
          },
          nogil(), "Makes a Leaf and drops it on a native thread.");
      testing.def(
          "check_leaf_releasing_a_wrapper", []() { (void)LeafOwningCounted::Create(); },
          "Drops a leaf that owns a wrapper, which sanitizer builds abort on.");
      testing.def(
          "check_leaf_blocking", []() { (void)LeafBlocking::Create(); }, nogil(),
          "Drops a leaf that blocks on a libwebrtc thread, which sanitizer builds abort on.");
      pybind11::class_<Throwing, std::shared_ptr<Throwing>>(testing, "Throwing",
                                                            "A NativeObject counted under 'Throwing', made by Create.")
          .def(pybind11::init(nogil_factory(+[](bool fail) { return Throwing::Create(fail); })), pybind11::arg("fail"),
               "Raises ValueError from the constructor when fail is set.");
    }

    void BindRegistryAndEvents(pybind11::module &testing) {
      pybind11::class_<Emitting, std::shared_ptr<Emitting>>(testing, "Emitting",
                                                            "A NativeObject with a 'value' event, bound to a mailbox.")
          .def(pybind11::init([]() { return Emitting::Create(); }))
          .def_property_readonly("id", &Emitting::Id, "The id of the object, never reused.")
          .def("bind", &Emitting::Bind, nogil(), pybind11::arg("mailbox"),
               "Binds the object to a mailbox: the first binding wins, until its mailbox is closed.")
          .def(
              "inherit", [](Emitting &self, const Emitting &parent) { self.Inherit(parent); }, nogil(),
              pybind11::arg("parent"), "Takes the binding of a parent.")
          .def("unbind", &Emitting::Unbind, nogil(), "Drops the binding.")
          .def_property_readonly("bound", &Emitting::IsBound, "Whether bound to a mailbox that isn't closed.")
          .def("emit", &Emitting::EmitValue, nogil(), pybind11::arg("value"),
               "Posts a 'value' event whose args are (self, value), or nothing when unbound.");
      pybind11::class_<IdentityHandle>(testing, "Identity", "A libwebrtc-like object with an identity.")
          .def(pybind11::init<>());
      pybind11::class_<Registered, std::shared_ptr<Registered>>(testing, "Registered",
                                                                "The wrapper of an Identity, made by a Registry.")
          .def_property_readonly("id", &Registered::Id, "The id of the object, never reused.")
          .def_property_readonly("createdOnSignalingThread", &Registered::CreatedOnSignalingThread,
                                 "Whether the constructor ran on the signaling thread of the default factory.");
      testing.def(
          "registered",
          [](const IdentityHandle &identity) {
            return Registered::registry().GetOrCreate(PeerConnectionFactory::GetOrCreateDefault(), identity.object);
          },
          nogil(), pybind11::arg("identity"), "The Registered wrapper of an identity, created on first use.");
      testing.def(
          "find_registered",
          [](const IdentityHandle &identity) { return Registered::registry().Find(identity.object.get()); }, nogil(),
          pybind11::arg("identity"), "The live Registered wrapper of an identity, or None.");
    }

    void BindMailbox(pybind11::module &testing) {
      testing.def(
          "post",
          [](Mailbox &mailbox, const std::string &name, int64_t value) {
            mailbox.Post(
                Record{.name = InternedForever(name), .args = [value]() { return pybind11::make_tuple(value); }});
          },
          nogil(), pybind11::arg("mailbox"), pybind11::arg("name"), pybind11::arg("value"),
          "Posts an event record without a target, whose args are (value,).");
      testing.def("post_from_threads", &PostFromThreads, nogil(), pybind11::arg("mailbox"), pybind11::arg("threads"),
                  pybind11::arg("count"),
                  "Starts native threads that each post count 'posted' records with args (thread, i), and joins them.");
      testing.def(
          "post_unconvertible",
          [](Mailbox &mailbox) {
            mailbox.Post(
                Record{.name = "unconvertible", .args = []() { return pybind11::make_tuple(Unconvertible{}); }});
          },
          nogil(), pybind11::arg("mailbox"), "Posts a record whose args don't convert to Python.");
      testing.def(
          "complete_unconvertible",
          [](std::shared_ptr<Mailbox> mailbox, uint64_t token) {
            const Completion completion(std::move(mailbox), token);
            completion.SucceedWith([]() { return Unconvertible{}; });
          },
          nogil(), pybind11::arg("mailbox"), pybind11::arg("token"),
          "Settles a completion of the token with a value that doesn't convert to Python.");
      testing.def(
          "complete",
          // NOLINTNEXTLINE(bugprone-easily-swappable-parameters): mirrors complete(mailbox, token, value)
          [](std::shared_ptr<Mailbox> mailbox, uint64_t token, int64_t value) {
            const Completion completion(std::move(mailbox), token);
            completion.Succeed(value);
          },
          nogil(), pybind11::arg("mailbox"), pybind11::arg("token"), pybind11::arg("value"),
          "Settles a completion of the token with the value.");
      testing.def(
          "fail",
          [](std::shared_ptr<Mailbox> mailbox, uint64_t token) {
            const Completion completion(std::move(mailbox), token);
            completion.Fail(RTCCallbackException(webrtc::RTCErrorType::INTERNAL_ERROR, "The operation failed"));
          },
          nogil(), pybind11::arg("mailbox"), pybind11::arg("token"), "Fails a completion of the token.");
      testing.def(
          "abandon",
          [](std::shared_ptr<Mailbox> mailbox, uint64_t token) {
            std::thread([mailbox = std::move(mailbox), token]() {
              const Completion completion(mailbox, token);
            }).join();
          },
          nogil(), pybind11::arg("mailbox"), pybind11::arg("token"),
          "Destroys an unsettled completion of the token on a native thread.");
    }

    void BindSockets(pybind11::module &testing) {
      testing.def("sibling_sockets", &NetworkSocketServer::SiblingsMade,
                  "How many connected sibling sockets the network threads of the process made.");
      testing.def("abandoned_sibling_sockets", &NetworkSocketServer::SiblingsAbandoned,
                  "How many sibling sockets were found shut down and closed, their destinations given back.");
      testing.def(
          "udp_receive_buffer",
          []() {
            const auto factory = PeerConnectionFactory::GetOrCreateDefault();
            auto *thread = factory->workerThread();
            return BlockingCallOn(thread, [thread]() {
              const std::unique_ptr<webrtc::Socket> socket(thread->socketserver()->CreateSocket(AF_INET, SOCK_DGRAM));
              int size = -1;
              if (socket) {
                (void)socket->GetOption(webrtc::Socket::OPT_RCVBUF, &size);
              }
              return size;
            });
          },
          nogil(), "The receive buffer of a new UDP socket of the network thread, in bytes as the kernel reports it.");
    }

    void BindSFrame(pybind11::module &testing) {
      testing.def(
          "sframe_skip_counters",
          [](SFrameTransform &transform, uint64_t next) { transform.Context().SkipCounters(next); },
          pybind11::arg("transform"), pybind11::arg("next"),
          "Sets the counter of the next frame an SFrame transform encrypts.");
    }

  } // namespace

  void Testing::AnnounceDataChannel(RTCPeerConnection &connection, const std::string &label, uint16_t priority) {
    webrtc::DataChannelInit init;
    init.priority = webrtc::PriorityValue(priority);
    const auto channel = connection.connection()->CreateDataChannelOrError(label, &init);
    if (!channel.ok()) {
      throw std::runtime_error(channel.error().message());
    }
  }

  void Testing::BindDataChannels(pybind11::module &testing) {
    testing.def("announce_data_channel", &AnnounceDataChannel, nogil(), pybind11::arg("connection"),
                pybind11::arg("label"), pybind11::arg("priority"),
                "Opens a data channel that only the remote peer uses, announced with any priority number.");
  }

  void Testing::Init(pybind11::module &m) {
    auto testing = m.def_submodule("_testing", "Hooks into the native threads and primitives, for the tests");
    BindThreads(testing);
    BindObjects(testing);
    BindRegistryAndEvents(testing);
    BindMailbox(testing);
    BindSockets(testing);
    BindDataChannels(testing);
    BindSFrame(testing);
  }

} // namespace python_webrtc
