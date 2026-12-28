# Native code

## Words

- **Network thread**: libwebrtc's name for the thread `workerThread()` returns. Here both are one thread.
- **Mailbox**: the queue of one event loop. Native threads put events into it, the loop takes them out in order.
- **Dispatcher**: the one native thread that enters Python, only to wake a loop. It also destroys our objects.
- **Surfaced**: a value Python sees change only when the event about the change is delivered. libwebrtc is ahead.
- **Shown**: what Python sees now. A gathered candidate is in the shown description only once its `icecandidate` event
  is delivered, as the WebRTC specification adds it to the description in the task that fires the event.
- **Snapshot**: a copy of the descriptions and transceivers, taken at a change and shown at its event.
- **Generation**: a counter that grows when the descriptions may have changed, so a copy with an older one isn't used.
- **Held**: kept back for now. Events are held while a description is being set, messages until their channel opens.
- **Adopt**: a connection gives a new wrapper its event loop to post to and a way back to the connection.
- **Leaf lock**: a lock under which no other lock is taken, and no thread is waited for.

## Choices in a connection

- The signaling thread delivers every state change, which keeps them in order and leaves the network thread to media.
- `_factory` is the first member of `RTCPeerConnection`, so it's destroyed last: other members still need its threads.
- A data channel sends all waiting messages in one task. With a task each, the network thread waits on its queue's lock.

## Threads

Native threads never run Python. libwebrtc's signaling and worker threads, and the media threads (capture, decoders,
the audio device, frame transformers), only post records to the mailbox of an event loop. A post wakes the loop
through the mailbox's wake fd, or through the Dispatcher, the one thread that enters Python, only to wake a loop. The
loop then converts the records and runs the handlers. Python code and the garbage collector therefore only run on
Python threads.

The extension doesn't need the GIL (`mod_gil_not_used`): on a free-threaded build, Python threads call one wrapper
at once, so every member a bound method touches is immutable after construction, atomic, or guarded by the
wrapper's mutex; what wraps on the signaling thread (`Registry`, a connection's `Wrap`) is serialized there.

A deadlock needs a thread that waits for another while holding something the other one needs. So:

### Don't wait while holding a lock

If a libwebrtc thread may take a mutex, lock it with `TrackedLock` and wait with `BlockingCallOn`:

```cpp
const TrackedLock lock(_connectionMutex);
BlockingCallOn(_factory->workerThread(), [&]() { /* ... */ });  // aborts: a TrackedLock is held
```

`BlockingCallOn` aborts instead of deadlocking, so the mistake fails the first test that gets there. Always use it
rather than `thread->BlockingCall`. Beware of waits that don't look like one: libwebrtc proxies (a track's
`AddOrUpdateSink`, a connection's `GetSctpTransport`) call over to their thread and wait too.

Data under a mutex is `RTC_GUARDED_BY` it, and a function called with it held is `RTC_EXCLUSIVE_LOCKS_REQUIRED`. Take the
mutex with `std::scoped_lock`, `TrackedLock`, or `WaitableLock` for a condition variable or an early unlock: clang's
thread safety analysis follows these, but not `std::unique_lock`.

A Clang build warns about a violation of these or of `RTC_RUN_ON`, and clang-tidy fails on it. Neither sees which thread
a lambda is sent to, and `BlockingCallOn` doesn't check it: `AssertRunsOn` does, in sanitizer builds.

### Detach from Python while waiting

Bind blocking methods with `nogil()`, or detach with `gil_release` before waiting. No native thread needs Python, so
this isn't about deadlocks: an attached thread that waits holds up the other Python threads and, on free-threaded
builds, the garbage collector's stop-the-world pause. A constructor that waits is bound with `nogil_factory`: a call
guard would also cover registering the new instance, which needs Python.

Sanitizer builds abort on a `BlockingCallOn` from an attached thread, and on a libwebrtc or media thread that is
attached when it posts (`utils/libwebrtc_thread.h`). `tests/repo_rules/test_native_rules.py` checks the rules a grep can.

### Constructors and destructors

- Create wrappers with `NativeObject<T>::Create` or a `Registry`. Construct them outside locks.
- Don't wait in a constructor: post the setup to its thread instead.
- Destructors run on the Dispatcher, never on a libwebrtc or Python thread, so they may wait for libwebrtc threads.
  Leaves are the exception.
- A leaf (`kLeaf = true`, such as `RTCEncodedFrame`) is destroyed wherever its last reference drops, so its members
  only free memory: no waits, posts, wrappers or task queues (`tests/repo_rules/test_native_rules.py` lists the allowed types).

A `Registry` constructs its wrappers on the signaling thread, where their observers are registered, except a data
channel's: libwebrtc calls it on the network thread, where it reads the channel's state and registers.
Sanitizer builds abort on a non-leaf destructor off the Dispatcher and on a leaf's that blocks or releases a wrapper;
a constructor that throws is the exception: the half-made object is destroyed where it was made. The factory and the
ICE, DTLS and SCTP transports still wait in their
constructors.

### The Dispatcher and mailboxes

- `Dispatcher` (`utils/dispatcher.h`): one detached thread, the only native thread that enters Python, and only to
  wake a loop (`webrtc.runtime.loops._wake_loop_of`). Before 3.15 it takes the GIL; from 3.15 it uses PEP 788. It also runs
  the destructors handed to `Destroy`, one at a time, detached.
- At exit, `StopAtExit` blocks new entries (waits, bounded, for one in progress) and leaks queued destructors.
  Before 3.14, a detached thread that would take the GIL back waits for the process to end instead (`gil_release`),
  and so does one that Python ends inside a native frame on Linux (`forced_unwind.cpp`).
- On free-threaded builds, a thread waiting for a lock of pybind11 may be given it and then be hung by Python at exit,
  owning it for good. So the first class or instance of pybind11 destroyed at exit, when no other thread runs Python,
  makes the locks anew (`pybind11_locks.cpp`). A `pybind11::native_enum` would be destroyed past it, so none is bound.
- After a fork, the child restarts the thread, leaks the parent's queued work, never destroys pre-fork objects
  (`Destroy` takes a generation) and remakes the registries (`ForkLocal`), which a parent thread may have held locked.
  Python starts over too: the module locks are renewed, the parent's loop states are left alone, and its connections,
  tracks and other objects that need threads raise `RuntimeError` (`webrtc.runtime.native_object`), as their threads
  don't exist.
- `Mailbox` (`utils/mailbox.h`): one event loop's record queue. Native threads post events, completions and markers
  under its leaf mutex; a post into an empty mailbox wakes the loop. The loop takes records in order and converts
  them there, each once. An event that can't be converted is reported and skipped. Closing drops queued and later
  records.
- Direct wake: from its first drain, a loop that can `add_reader` (not on Windows) watches the mailbox's wake fd
  (`enableWake`: an eventfd on Linux, a pipe elsewhere). A wake writes to it under the mutex instead of waking the
  Dispatcher. The loop empties it (`ackWake`) before taking records, so a later post's wake isn't lost. `Close`
  closes it under the same mutex, after Python removes the reader, so no post writes to a closed or reused fd. A
  forked child, a parked `dispatcher.wake` and `LoopState.watches_pipe = False` (tests) wake through the Dispatcher.
- A method that completes later (`createOffer`, `getStats`...) takes `(mailbox, token)` from `native_calls.call_native`
  and wraps them in a `Completion` first thing. It's settled once with `Succeed(...)` or `Fail`; destroyed unsettled
  (e.g. a callback libwebrtc drops), it fails with `InvalidStateError`; a result that can't be converted to Python
  fails it too. At exit, `loops._release_every_state_at_exit` cancels the calls in flight before the Dispatcher stops.
- Classes with events derive from `Emitter<T>`: `Emit(name, args...)` copies native args into a record for the
  object's `Binding`, or does nothing while unbound. Python binds an object when it wraps it on a running loop; the
  first binding holds until that loop is released. Children the connection creates natively inherit its binding, so
  their records queue behind the parent's event. Closing a connection unbinds its children (`Surfaced` reads
  `IsBound()`). `HeldEvents` only orders events inside libwebrtc callbacks.
- Every event first reaches `_apply_event()` of its Python object, so attributes change along with it, then the handlers.
  An event whose name starts with `_`, like `_sent`, is internal: it only reaches `_apply_event()`.
- A description operation holds its events (`HeldOperationEvents`) until it completes, taking the hold in its first
  signaling task, which runs after the previous operation released its own.
- `DefineBinding(cls)` defines `_bind`, `_bound` and `_mailbox` per class, not on a pybind base: a base method costs a
  derived-to-base cast per call (6–8 µs vs 0.1 µs).
- `NativeObject<T>` (`utils/native_object.h`) counts objects per `T::kName` (`AliveCounts()`) and exposes `_id`,
  which `webrtc.runtime.lifetime` keys one Python wrapper on. A `Registry` (`interfaces/registry.h`) keeps one wrapper per
  libwebrtc object. `wrtc._testing` exposes these plus parking points (`utils/parking.h`) that stop a native thread
  where a test needs it.
- Task queues (`utils/task_queue_factory.h`): libwebrtc's default ones, deletable from their own task, as a transform
  delegate's last reference does. Later tasks don't run; the Dispatcher joins the thread.
- libwebrtc announces a remote data channel (`OnDataChannel`) before opening it. Sends in between are held until it
  opens, and a `close()` meanwhile waits for them; they're dropped if the remote side or the connection closes it.

### The network thread's sockets

`NetworkSocketServer` makes the sockets of the network thread; on Apple it waits with kqueue instead of poll. Its UDP
sockets are `DrainingSocket`s, which repeat the read event until nothing is queued.

Once traffic with one address is steady both ways, a `DrainingSocket` makes a **sibling**: a second socket on the same
local address, connected to the remote one, which spares the kernel a route and a socket lookup per datagram. What the
original socket had queued is read before the sibling, as SCTP takes datagrams out of order for loss. A sibling that
can't be made, or that macOS's firewall shuts down, is given up for good: another try costs a socket and a bind.

## Ownership

One direction: Python → C++ → libwebrtc.

- C++ never holds a Python object: no `pybind11::object`, `function` or `handle` member or capture. Python state
  lives on the Python wrapper; native state that Python sets is converted to native values. (The only exception is
  the Dispatcher's wake function.) `tests/repo_rules/test_native_rules.py` checks it.
- libwebrtc objects: `webrtc::scoped_refptr`. Our wrappers: `std::shared_ptr`, created by `NativeObject::Create`,
  which destroys them on the Dispatcher.
- Parents hold children; children hold their parent weakly (`weak_from_this()`). Shared services (the factory, the
  Dispatcher, mailboxes) are held strongly and hold no wrappers. A mailbox's records keep their source until drained
  or dropped, the only allowed cycle.
- A task posted to another thread that captures `this` goes through `Guard(...)`, so it does nothing once the
  wrapper is gone. A `BlockingCallOn` capturing `this` is fine: the caller waits for it. A callback that can't be
  unregistered is ended by `Disarm()` at the start of the destructor, which then waits for the callback's thread once.
- Raw pointers never own: they point to libwebrtc observers and callbacks, or into C APIs. A raw pointer libwebrtc
  hands over to own (`OnSuccess(SessionDescriptionInterface *)`) goes into a `std::unique_ptr` right away.
- A libwebrtc enum is a `StrEnum` (`enums/enums.h`). Every file that binds one includes that header: without it pybind11
  silently uses its own caster. No enum is a `pybind11::native_enum`, see `pybind11_locks.cpp` below.
- An event's arguments are native values copied or moved at `Emit`; they're converted to Python on the loop thread.
- Registries and the Dispatcher are leaked on purpose (`static auto *x = new ...`, `ForkLocal`): native threads can
  outlive static destructors at exit.

## Lifetime

Python decides how long an unreferenced object lives. Ownership is a tree, and each owner holds its objects in a `Kept`
(`webrtc/runtime/kept.py`):

- **An event loop** keeps its open connections, with or without handlers. It also keeps tracks that have handlers, as
  a remote track fires `ended` after its connection closed, and ICE transports created without a connection.
- **A connection** keeps its channels, transports, streams, transforms and DTMF senders that have handlers.
- Nothing keeps any other object, such as a transform not set yet or a local stream: it fires no events by itself.

An object is let go when it's over (`_over()`), when its last handler is removed, or when its owner ends: a connection
by `close()`, a loop by closing or being collected. An object that is over stays so. A released loop also closes its
mailbox and drops the queued records, cancels its pending calls, runs the drop handlers of callbacks posted into it, and
removes the handlers registered on it. Everything else is plain Python garbage.

What this doesn't promise:

- A connection nobody closes stays until its loop closes, even without handlers.
- A DTMF sender with handlers stays until its connection closes, not until its last tone: `insert_dtmf()` on another
  thread may add tones as the last one plays.
- A channel with handlers stays until it closes, even if none of the events they handle can fire any more.
- A channel without handlers isn't kept for its queued data: the native connection holds the channel and sends it.

An object is used from one loop at a time: the first one using it, or that of its connection, until that loop closes.
Handlers and awaited calls from another loop raise `InvalidStateError` (`_claim_for_running_loop()`, `_check_loop()`), so
events are never forwarded between loops, and a handler is only accepted on an object bound to its loop. `close()`,
`stop()`, `off()` and `send()` come from any thread. Three rules make that safe, whatever the order of the threads:

- **Keep, then look whether it's over.** Whoever ends an object does the opposite: it ends the object, then lets go of
  it. The one that comes last sees the other. `Kept` does the same with the end of its owner.
- **Handlers and keeping change under one lock.** Whether an object has handlers is read, and the object is kept or let
  go, under the lock of its handlers. So an `off()` never lets go of an object another thread just added a handler to.
- **`close()` and `stop()` unbind the object**, so `_let_go()` gets the loop it was bound to from the native call that
  unbound it (`Unbind()` returns the mailbox's id). A loop read before the call may be stale. An object ended by the peer
  is let go after its last event, by the loop delivering it.

More facts:

- A child kept by a connection that already closed is no leak: nothing keeps that connection any more.
- A call that replaces an object returns the one it replaced (`_setTransform()`), which is then let go. One read before
  the call may be stale: another thread may have replaced it meanwhile.
- A `Surfaced` value is pinned before its live value moves, under the writer's lock. A `Surfaced` lock is a leaf.
- Each class's `_open()` is its delivery gate: once it's false, even queued events don't fire (a stopped track, a
  detached transform, a closed connection). The base gate is "its connection isn't closed".
  `tests/events/test_delivery_gates.py` lists every class's gate; a new class with events is added there.
- Streams aren't shared between loops: one belongs to the first loop using it until that loop closes, and its
  public methods (`@on_home_loop`) raise `InvalidStateError` from another loop.

## Debugging a hang

Get the stacks of every thread first: `make stacks PID=...` (`O=--signal` adds the Python stacks on the process's
stderr); `make hunt` does this on every hang, see `scripts/debug/README.md`. By hand on Linux, gdb breaks under the
ASan preload: `env -u LD_PRELOAD gdb -p PID -batch -ex "thread apply all bt"`.

Use the `make asan` or `make tsan` build, which has symbols. TSan reports locks taken in opposite orders, but not a
thread waiting for another. A rare race is easier to reproduce by forcing the order (see the tests in
`tests/robustness/test_threads.py`) than by running it in a loop.
