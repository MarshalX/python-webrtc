# Change Log

## Unreleased

* **Breaking:** an object is used from one event loop at a time, the first one that uses it, until that loop closes. Handlers and awaited calls from another loop raise `InvalidStateError` instead of being forwarded between the loops. This includes `get_stats()` from a monitoring thread with its own loop: call it with `asyncio.run_coroutine_threadsafe(pc.get_stats(), loop)`. Called directly on a connection nobody has used yet, it makes the monitoring loop the owner, and the main loop gets the error. As before, `close()`, `stop()`, `off()` and `send()` stay callable from any thread, but the compat layer's `close()` and `stop()` raise too. `webrtc.media_devices` can be used from several loops, but only keeps the handlers of the last one that registered any by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* **Breaking:** an open connection stays alive until `close()` or until its event loop closes, with or without handlers. One without handlers used to be collected once nothing referenced it. A forgotten connection keeps its sockets and memory while the loop runs, even once it failed, and a server that forgets them runs out of file descriptors, so that new connections never connect: always call `close()`, or use `async with`. Its channels, transports, streams, transforms and DTMF senders stay alive from their first handler until they end, their handlers are removed or the connection closes: a DTMF sender used to be let go after its last tone, and a channel once the events it had handlers for were over. A channel without handlers is no longer kept while it has queued data, which the connection still sends by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* **Breaking:** the modules `webrtc.base` and `webrtc.utils.events` are gone: import `WebRTCObject`, `EventTarget`, `UniformEventTarget`, `HandlerDecorator`, `Handler` and `AnyHandler` from `webrtc`. `Dictionary` moved from `webrtc.models.dictionary` to `webrtc.utils.dictionary` by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Add a Gemini Live voice chat example that connects to Google directly over WebRTC, from the terminal by [@MarshalX](https://github.com/MarshalX) in [#289](https://github.com/MarshalX/python-webrtc/pull/289)
* Add an OpenAI GPT-Live video chat example that shows the model your camera or screen, and let the voice example search the web by [@MarshalX](https://github.com/MarshalX) in [#290](https://github.com/MarshalX/python-webrtc/pull/290)
* Mark AgentScope as tested on the compat layer by [@MarshalX](https://github.com/MarshalX) in [#282](https://github.com/MarshalX/python-webrtc/pull/282)
* Export `Handler` and `AnyHandler`, the types of event handlers for annotations, from `webrtc`. See [Typing handlers](https://wrtc.marshal.dev/guides/events/#typing-handlers) by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Emit a `ResourceWarning` for a connection garbage collected without being closed, such as a forgotten one once its event loop closed. Python hides these warnings by default: show them with `python -X dev` or `-W default::ResourceWarning` by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Speed up small data channel messages on uvloop: they are as fast as on asyncio, and were about 79% slower by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Objects created before a fork raise `RuntimeError` in the child instead of hanging. The child can create its own, and the parent's pending calls and event loop are left alone by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* At sample rates not divisible by 100, the length of generated audio frames varies by one sample, so the audio no longer drifts. Peers get it resampled to 48 kHz by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Fix an abort when a sender's track source or a content hint changes after a rolled back offer by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix a `MediaStream` keeping pointers to tracks it refused because another one has the same native id by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix objects staying in memory: a track or an ICE transport that gets its first handler while it's stopped, a transform replaced by two threads at once or set as its connection closes, and the channels and transforms of a connection closed when no open event loop holds it by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix `RTCIceTransport.stop()` leaving the sockets of a standalone transport open by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix a hang at exit on Python 3.9–3.13 when a daemon thread collects garbage, and a deadlock when a finalizer uses an object while another is being created by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix an abort at exit on Linux before Python 3.14 when a thread waits for Python in native code, and a hang in a child forked during exit by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Fix a busy data channel's connected socket no longer being read on Linux after the system reports a closed remote port by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix `get_stats()` failing for data channel labels that JSON has to escape by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix a message lost when a `datachannel` handler calls `send()` and then `close()`, and `buffered_amount` not dropping when the event loop closes first by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix a `negotiationneeded` event held back by an operation never firing when that operation is dropped with its task by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix events no longer delivered after a `KeyboardInterrupt` during their delivery, or on an event loop that can't watch another file descriptor by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix audio with 3, 5 or 7 channels, or a rate above 192 kHz, silently not sent: peers get its first two channels, or 48 kHz by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix a burst of the missed audio and video frames after a stall: they are skipped by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Fix video frames with a side over 65535 pixels sent corrupted: they stay local by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Fix a disabled video track turning black for peers after 4 s: it takes about 0.2 s, also for large VP8 and VP9 video by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Fix the parameters of an ICE transport lost once it's bundled away or its connection closes by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Fix the errors of an `SFrameTransform` piling up while the event loop is blocked: at most 60 wait, and later ones are dropped by [@MarshalX](https://github.com/MarshalX) in [#291](https://github.com/MarshalX/python-webrtc/pull/291)
* Fix the compat layer sending video frames stored bottom-up, as flipping filters leave them by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix `webrtc.pipecat` accepting a second client in one-connection mode while the first is being answered, and refusing new ones after a failed restart. `close()` also ends connections being started, and a canceled request disconnects its connection by [@MarshalX](https://github.com/MarshalX) in [#287](https://github.com/MarshalX/python-webrtc/pull/287)
* Fix an encoded frame copied while another thread writes it: the copy could come out empty, and is now complete or raises `DataCloneError` by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix changes to an encoded frame's `data` lost when two threads read it first at once, or when it's assigned while another thread writes the frame by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix a state read on another thread, such as `ice_gathering_state` or a track's `muted`, sometimes changing before its event by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix `mute` and `unmute` events arriving out of order when two threads set `muted` of a generator by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix the `priority` of a data channel opened by a peer that announces a number between the standard ones: 150 reads `low`, not `very-low`, as the specification says by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix a data channel closed right after its creation sometimes never firing `close` by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix a rare hang at exit on free-threaded Python while daemon threads use the library by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix `Future exception was never retrieved` in the log when a transform is removed, or a stream fails, just as the event loop stops by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix `ReadableStream.pipe_to` ending late or with the wrong error: it ends as soon as either stream fails or closes, raises that stream's error, writes every chunk it read first, and cancels the source of a closed destination instead of dropping its chunks by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Canceling the future of `ReadableStream.pipe_to` cancels the source too, not only aborts the destination, as the specification says. The future doesn't wait for the source to finish canceling. Set `prevent_cancel` to keep reading the source afterwards by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix `ReadableStream.pipe_to` canceled right after the call leaving both streams locked, and a chunk that arrives together with the cancellation being lost with `prevent_abort` by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix the compat layer's `close()` and `stop()` failing halfway when a remote track is read on another event loop, or a handler raises: they run to the end, a waiting `recv()` raises `MediaStreamError` on its own loop, and the first error still reaches the caller by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix the compat layer's `close()`, `stop()`, `replaceTrack()` and `removeTrack()` raising `Event loop is closed` when the loop that sent a track was closed before them, and asyncio then logging `Task was destroyed but it is pending!` by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix a connection moved to a new event loop sometimes never finishing its next call, if the old loop was closed while a call waited by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix a compat layer connection that sends a `MediaRelay` track staying in memory for good when its event loop closed before `close()` by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix a compat layer connection sending nothing when it relays a source that an unclosed connection of an earlier, closed event loop relayed too by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix `webrtc.pipecat`'s `disconnect()` raising `Event loop is closed` and leaving the connection open when the loop that answered the client was closed before it. The bot's audio and video tracks end then too, and `on_client_disconnected` is called by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix `webrtc.pipecat`'s `disconnect()` leaving the connection open when the event loop was closed while an answer waited for candidates by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix a data channel's `buffered_amount` dropping when its connection closes, or when the peer closes the channel before it opens: the bytes not reported as sent stay counted, as the specification says by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix H.264 video sent about 0.5 s late on Macs without a hardware encoder, such as virtual machines: the software one held about 13 frames back by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* Fix `typing.get_type_hints()` raising `TypeError` for some classes, such as `DOMRectReadOnly`, on Python 3.9 and 3.10 by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)
* `generate_key_frame()` and `send_key_frame_request()` of a transform removed from its sender or receiver ask for the key frame and return, instead of raising `InvalidStateError`, as the specification says. A `generate_key_frame()` still waiting when the transform is removed raises as before by [@MarshalX](https://github.com/MarshalX) in [#292](https://github.com/MarshalX/python-webrtc/pull/292)

## Version 0.2.1

**02.11.2026**

* Fix `wrtc[pipecat]` missing FastAPI, which `webrtc.pipecat.request_handler` imports by [@MarshalX](https://github.com/MarshalX)

## Version 0.2.0

**02.11.2026**

**🤖 Pipecat bots run on the engine: install `wrtc[pipecat]` and change the imports, and clients stay as they are. See [Use with Pipecat](https://wrtc.marshal.dev/guides/pipecat/)**

**🧩 More libraries built on aiortc run on the compat layer unchanged, with `webrtc.aiortc.install_alias()`**

**🔌 Clients that can't use UDP reach a server over TCP, without TURN, with `RTCConfiguration.tcp_listen`. See [Clients without UDP](https://wrtc.marshal.dev/guides/connections/#clients-without-udp)**

* Add `webrtc.pipecat`, Pipecat's SmallWebRTC transport on the native API, installed with `wrtc[pipecat]`, with `install_alias()` for Pipecat's development runner by [@MarshalX](https://github.com/MarshalX) in [#277](https://github.com/MarshalX/python-webrtc/pull/277)
* Add a Pipecat voice bot example, with an echo that needs no keys by [@MarshalX](https://github.com/MarshalX) in [#277](https://github.com/MarshalX/python-webrtc/pull/277)
* Add `webrtc.aiortc.install_alias()`, which makes `import aiortc` give the compat layer, for libraries that import aiortc themselves by [@MarshalX](https://github.com/MarshalX) in [#276](https://github.com/MarshalX/python-webrtc/pull/276)
* Add aiortc's `rtp`, `jitterbuffer`, `utils` and `clock` modules and the ICE server helpers of `rtcicetransport` to the compat layer by [@MarshalX](https://github.com/MarshalX) in [#276](https://github.com/MarshalX/python-webrtc/pull/276)
* Drop a compat layer track's buffered frames when its receiver's `_enabled` is set to `False`, and add the track's `_queue`, for libraries that skip stale frames by [@MarshalX](https://github.com/MarshalX) in [#276](https://github.com/MarshalX/python-webrtc/pull/276)
* Add `RTCConfiguration.tcp_listen` for clients without UDP, also on `webrtc.pipecat`'s connection and request handler by [@MarshalX](https://github.com/MarshalX) in [#278](https://github.com/MarshalX/python-webrtc/pull/278)
* Add a library comparison guide, a README demo and copy-page actions to the docs by [@MarshalX](https://github.com/MarshalX) in [#271](https://github.com/MarshalX/python-webrtc/pull/271)
* Fix a video frame leak in the compat layer when a sender's track is replaced or stopped by [@MarshalX](https://github.com/MarshalX) in [#278](https://github.com/MarshalX/python-webrtc/pull/278)
* Fix compat layer audio `pts` falling behind after dropped audio by [@MarshalX](https://github.com/MarshalX) in [#278](https://github.com/MarshalX/python-webrtc/pull/278)
* Fix a cancelled stream read losing the next chunk by [@MarshalX](https://github.com/MarshalX) in [#278](https://github.com/MarshalX/python-webrtc/pull/278)
* Fix ICE and DTLS transport states changing before their events by [@MarshalX](https://github.com/MarshalX) in [#278](https://github.com/MarshalX/python-webrtc/pull/278)
* Fix the docs' contrast, mobile overflow and dead API links by [@MarshalX](https://github.com/MarshalX) in [#275](https://github.com/MarshalX/python-webrtc/pull/275)

## Version 0.1.0

**24.10.2026**

**🧪 The first beta: the API follows the specifications and is ready to build on, while compatibility between versions isn't guaranteed until 1.0.0**

**⚡ Data channels move 1.2–2.1 Gbps, 7.7–14.6x aiortc's throughput at 10–15% of its CPU per MB. See the [benchmarks](https://wrtc.marshal.dev/benchmarks/)**

**🚀 A data channel opens 3.5 ms after `createOffer`, 7–8x faster than aiortc, and `getStats` takes 1.7 instead of 4.2 ms**

**🎥 Simulcast for every encoder, and H.264 on macOS that recovers from encoder faults and falls back to OpenH264**

**🧭 Transceiver, ICE, SCTP and track state change with the events that report them, as in browsers**

**🧩 [Examples](https://wrtc.marshal.dev/examples/) of a server for a browser page, a Gemini Live voice agent, and WHIP/WHEP streams**

* Add simulcast for every encoder, on Windows too: each layer is sent in the negotiated codec at its scaled size, whether or not the encoder does simulcast itself. VP9 and AV1 need a `scalabilityMode` such as `L1T1` for each layer by [@MarshalX](https://github.com/MarshalX) in [#254](https://github.com/MarshalX/python-webrtc/pull/254)
* Fall back to OpenH264, once `await webrtc.openh264.install()` has run, when VideoToolbox can't encode or decode by [@MarshalX](https://github.com/MarshalX) in [#254](https://github.com/MarshalX/python-webrtc/pull/254)
* Show transceiver, ICE, SCTP and track state with the events that change them: `mid`, `currentDirection` and the selected candidate pair change when their event fires, not before by [@MarshalX](https://github.com/MarshalX) in [#259](https://github.com/MarshalX/python-webrtc/pull/259)
* Add a Python server for a browser page example: your camera comes back in grayscale, and Python answers a chat over a data channel by [@MarshalX](https://github.com/MarshalX) in [#268](https://github.com/MarshalX/python-webrtc/pull/268)
* Add a Gemini Live voice agent example, with the API key kept on the server by [@MarshalX](https://github.com/MarshalX) in [#268](https://github.com/MarshalX/python-webrtc/pull/268)
* Add a WHIP/WHEP example that plays a live stream in the terminal or publishes one by [@MarshalX](https://github.com/MarshalX) in [#268](https://github.com/MarshalX/python-webrtc/pull/268)
* Add llms.txt, Markdown versions of the docs pages and Context7 and DeepWiki configs by [@MarshalX](https://github.com/MarshalX) in [#265](https://github.com/MarshalX/python-webrtc/pull/265)
* Credit node-webrtc in the third-party licences by [@MarshalX](https://github.com/MarshalX) in [#262](https://github.com/MarshalX/python-webrtc/pull/262)
* Speed up connection setup: keep libsrtp initialized and the network list updated, start the network manager and create port allocators without waiting on the network thread by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Speed up the first connection by running libsrtp's self-tests on their own thread by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Gather a candidate pool without waits between phases, and add ICE candidates in one signaling task by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Cut thread hops from negotiation and `getStats`, and share concurrent `getStats` calls: 20 of them take 5.7 instead of 80.9 ms, renegotiation 22% less time and warm setup with trickle 18% less by [@MarshalX](https://github.com/MarshalX) in [#255](https://github.com/MarshalX/python-webrtc/pull/255)
* Cut signaling-thread waits from getters: `transceiver.mid` takes 1.0 instead of 9.8 µs, `sender.track` 38% less time, `getSelectedCandidatePair()` 46% less and renegotiation 15% less by [@MarshalX](https://github.com/MarshalX) in [#259](https://github.com/MarshalX/python-webrtc/pull/259)
* Speed up data channels on macOS and Linux with a second, connected socket for a busy peer. Set the `PythonWebRTC-ConnectedSockets` field trial to `Disabled` to turn it off by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Speed up data channel sends with one network-thread task per send, and skip the local address lookup on every UDP packet by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Convert received data channel messages once and deliver them with less Python per message by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Copy data channel messages once: 10–11% more throughput and 7–11% less CPU per MB for 1 KB messages by [@MarshalX](https://github.com/MarshalX) in [#252](https://github.com/MarshalX/python-webrtc/pull/252)
* Speed up event delivery, skip wake-ups while the event loop drains, and cache session descriptions between the events that change them by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Drop the unused audio processing and video render smoothing, which cost CPU on every received stream by [@MarshalX](https://github.com/MarshalX) in [#249](https://github.com/MarshalX/python-webrtc/pull/249)
* Send VP8 and H.264 at 720p with 6–9% less CPU per frame by [@MarshalX](https://github.com/MarshalX) in [#256](https://github.com/MarshalX/python-webrtc/pull/256)
* Wrap NV12 frames without copies, pass NV12 to VideoToolbox as it is, and pool frame buffers by [@MarshalX](https://github.com/MarshalX) in [#257](https://github.com/MarshalX/python-webrtc/pull/257)
* Copy video frame data once into pooled buffers, and convert VideoToolbox output to I420 in one pass by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Copy encoded frames less and cache RTP sources: 14% less CPU per transformed frame, `getSynchronizationSources()` in 1.3 instead of 14.8 µs. A transform now queues up to 60 unread frames instead of 120 by [@MarshalX](https://github.com/MarshalX) in [#258](https://github.com/MarshalX/python-webrtc/pull/258)
* Fix sockets raising SIGPIPE on macOS, which kills the process where its default handler is restored by [@MarshalX](https://github.com/MarshalX) in [#267](https://github.com/MarshalX/python-webrtc/pull/267)
* Fix data channel stalls under load: UDP sockets get a receive buffer of at least 8 MB, which `WebRTC-SetSocketReceiveBuffer` overrides. On Linux, raise `net.core.rmem_max` to allow it. See [Field trials](https://wrtc.marshal.dev/guides/field-trials/) by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Fix a VideoToolbox frame that fails after the encoder took it: the session restarts with a key frame by [@MarshalX](https://github.com/MarshalX) in [#254](https://github.com/MarshalX/python-webrtc/pull/254)
* Fix a connection kept alive after `close()` by the event loop it was bound to while closing by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Fix the operations of a closed event loop keeping their connections alive by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Fix the next operation starting before the code awaiting the previous one resumes, as in browsers by [@MarshalX](https://github.com/MarshalX) in [#259](https://github.com/MarshalX/python-webrtc/pull/259)
* Fix `addIceCandidate` without a remote description rejecting late; it now rejects at once by [@MarshalX](https://github.com/MarshalX) in [#261](https://github.com/MarshalX/python-webrtc/pull/261)
* Fix sends that fail as the remote end closes: they fire `error` with `data-channel-failure`, and their bytes stay in `bufferedAmount` by [@MarshalX](https://github.com/MarshalX) in [#252](https://github.com/MarshalX/python-webrtc/pull/252)
* Fix remote data channels collected before their `open` event by [@MarshalX](https://github.com/MarshalX) in [#259](https://github.com/MarshalX/python-webrtc/pull/259)
* Fix DTMF tones and gaps raised to longer minimums than the specification's by [@MarshalX](https://github.com/MarshalX) in [#253](https://github.com/MarshalX/python-webrtc/pull/253)
* Fix standalone ICE gathering waiting 1 s between phases and gathering passive TCP candidates, and gather IPv6 where the host has it by [@MarshalX](https://github.com/MarshalX) in [#253](https://github.com/MarshalX/python-webrtc/pull/253)
* Fix the end of candidates of an earlier remote description shown after an ICE restart by [@MarshalX](https://github.com/MarshalX) in [#253](https://github.com/MarshalX/python-webrtc/pull/253)
* Fix the audio capture time, so the jitter doesn't jump after a send pause by [@MarshalX](https://github.com/MarshalX) in [#253](https://github.com/MarshalX/python-webrtc/pull/253)
* Fix `VideoTrackGenerator` frames written back to back dropped as duplicates by [@MarshalX](https://github.com/MarshalX) in [#256](https://github.com/MarshalX/python-webrtc/pull/256)
* Fix relayed remote video not scaled down for its encoder at low bitrates, and a sent track's own sinks getting the encoder's smaller frames by [@MarshalX](https://github.com/MarshalX) in [#256](https://github.com/MarshalX/python-webrtc/pull/256)
* Fix encoded frames a transform drops staying in memory while the event loop is busy or closed by [@MarshalX](https://github.com/MarshalX) in [#260](https://github.com/MarshalX/python-webrtc/pull/260)
* Fix writes to a writable stream slowing down as its queue grows by [@MarshalX](https://github.com/MarshalX) in [#264](https://github.com/MarshalX/python-webrtc/pull/264)
* Fix the empty reason in the OpenAI example's connection error by [@MarshalX](https://github.com/MarshalX) in [#264](https://github.com/MarshalX/python-webrtc/pull/264)
* Fix the OpenAI example printing the API key in `--help` by [@MarshalX](https://github.com/MarshalX) in [#268](https://github.com/MarshalX/python-webrtc/pull/268)
* Fix the memory benchmark table when a run stops early at the memory limit, and benchmark charts crashing on a zero value or baseline by [@MarshalX](https://github.com/MarshalX) in [#264](https://github.com/MarshalX/python-webrtc/pull/264)
* Fix the connections guide's advice to wait for complete ICE gathering, which can take about 40 seconds with a STUN server by [@MarshalX](https://github.com/MarshalX) in [#268](https://github.com/MarshalX/python-webrtc/pull/268)

## Version 0.0.2

**15.10.2026**

**🔄 Coming from aiortc? Install `wrtc[aiortc]`, change `from aiortc` to `from webrtc.aiortc`, and your code runs on Chrome's engine. See the [migration guide](https://wrtc.marshal.dev/guides/aiortc/)**

**⚡ Data channels 14x faster (57 to 812 Mbps), 47x over 10 connections, with 88% less CPU per MB**

**🪶 80% less memory per audio connection, 27% less per data channel connection, 1450 connections instead of 200**

**📊 [Benchmarks](https://wrtc.marshal.dev/benchmarks/) against aiortc, Pion, libdatachannel and webrtc-rs: against aiortc, connections open 5–7x faster, a data channel moves 4.5–9x more data, and audio costs less CPU**

**🧪 Test coverage up to 93.4% for C++ and 99.0% for Python, with the bugs it found fixed**

* Add an aiortc compatibility layer with a migration guide by [@MarshalX](https://github.com/MarshalX) in [#245](https://github.com/MarshalX/python-webrtc/pull/245)
* Add benchmarks against four WebRTC libraries, with results and charts by [@MarshalX](https://github.com/MarshalX) in [#242](https://github.com/MarshalX/python-webrtc/pull/242)
* Add a benchmarks page to the docs, linked from the README and the docs home by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Speed up data channels: callbacks run on the network thread, every queued UDP datagram is read on a read event by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Wake event loops through the mailbox's eventfd or pipe instead of the Dispatcher thread: a native event reaches Python in 45 instead of 84 µs (p50), the Dispatcher stays for Windows by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Wait with kqueue on macOS by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Skip empty gathering phases: setup without trickle takes 5 instead of 125 ms by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Drop the RTC event log, share one receive buffer per thread, stop listening on TCP and regathering by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Cut audio CPU per stream by 41–47% by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Play Janus streams without an audio output, as on servers by [@MarshalX](https://github.com/MarshalX) in [#239](https://github.com/MarshalX/python-webrtc/pull/239)
* Fix `balanced` and `maintain-framerate` never lowering the resolution by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Fix active TCP candidates rejected as a bad port by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Fix data channel messages arriving before the channel is announced, and a channel released before its last message is sent by [@MarshalX](https://github.com/MarshalX) in [#243](https://github.com/MarshalX/python-webrtc/pull/243)
* Fix sends from the `datachannel` handler lost before the channel opens by [@MarshalX](https://github.com/MarshalX) in [#247](https://github.com/MarshalX/python-webrtc/pull/247)
* Fix SFrame video recovery, and H.264 and AV1 with raw packetization by [@MarshalX](https://github.com/MarshalX) in [#240](https://github.com/MarshalX/python-webrtc/pull/240)
* Fix descriptions lost and `iceGatheringState` reading `complete` after `close()` by [@MarshalX](https://github.com/MarshalX) in [#240](https://github.com/MarshalX/python-webrtc/pull/240)
* Fix key frame requests of a removed script transform never settling by [@MarshalX](https://github.com/MarshalX) in [#240](https://github.com/MarshalX/python-webrtc/pull/240)
* Fix the received `captureTime` counted from the NTP epoch by [@MarshalX](https://github.com/MarshalX) in [#240](https://github.com/MarshalX/python-webrtc/pull/240)
* Fix rollback allowed in the pranswer states by [@MarshalX](https://github.com/MarshalX) in [#240](https://github.com/MarshalX/python-webrtc/pull/240)
* Fix a `ValueError` in `set_parameters` for a codec without a MIME type by [@MarshalX](https://github.com/MarshalX) in [#240](https://github.com/MarshalX/python-webrtc/pull/240)
* Fix `maxMessageSize` of a dropped or closed SCTP transport by [@MarshalX](https://github.com/MarshalX) in [#240](https://github.com/MarshalX/python-webrtc/pull/240)
* Fix remote video sent on to another connection, and a local description missing the candidates gathered after the remote one was read by [@MarshalX](https://github.com/MarshalX) in [#245](https://github.com/MarshalX/python-webrtc/pull/245)
* Fix a loop closed while its drain was scheduled never being released by [@MarshalX](https://github.com/MarshalX) in [#241](https://github.com/MarshalX/python-webrtc/pull/241)
* Fix a closing connection and its channels being active but unbound, and loop release by [@MarshalX](https://github.com/MarshalX) in [#244](https://github.com/MarshalX/python-webrtc/pull/244)
* Fix a watched loop's state never released after the loop closes by [@MarshalX](https://github.com/MarshalX) in [#247](https://github.com/MarshalX/python-webrtc/pull/247)
* Fix an abort when a task queue is deleted from its own task by [@MarshalX](https://github.com/MarshalX) in [#247](https://github.com/MarshalX/python-webrtc/pull/247)
* Fix flaky waits in tests on free-threaded builds and slow cores by [@MarshalX](https://github.com/MarshalX) in [#241](https://github.com/MarshalX/python-webrtc/pull/241)
* Run tests in parallel and fix the test races it exposes by [@MarshalX](https://github.com/MarshalX) in [#247](https://github.com/MarshalX/python-webrtc/pull/247)

## Version 0.0.1

**12.10.2026**

**🔌 The whole WebRTC API is bound. Every interface, every method, every dictionary: all 154 binding issues of the [tracker](https://github.com/users/MarshalX/projects/1/views/1) are done, and the API goes beyond them**

**🎞 Media processing that not every browser ships yet: `MediaStreamTrackProcessor`, `VideoTrackGenerator` and `MediaStreamTrackGenerator`, with the `VideoFrame` and `AudioData` of WebCodecs**

**🔐 WebRTC Encoded Transform: the encoded frames of senders and receivers in Python with `RTCRtpScriptTransform`, and end-to-end encryption with SFrame**

**🎥 H.264 without bundling it: VideoToolbox on macOS, offered by default, and Cisco's OpenH264 binary on request elsewhere**

**🚀 Field trials and WARP: DTLS 1.3, SNAP and SPED cut round trips off connection setup**

**⚡ libwebrtc M152, pre-built wheels for Linux (x86_64 and aarch64), macOS and Windows, CPython 3.9 – 3.15, free-threaded 3.14t and 3.15t too**

**🧪 The public API follows the WebIDL of the specifications and runs the original web-platform-tests**

**📚 Fully reworked [docs website](https://wrtc.marshal.dev): a new theme, guides, examples and the full API reference**

What is bound, by specification:

* [WebRTC](https://w3c.github.io/webrtc-pc/): `RTCPeerConnection`, `RTCDataChannel`, `RTCRtpTransceiver`, `RTCRtpSender`, `RTCRtpReceiver`, `RTCDtlsTransport`, `RTCIceTransport`, `RTCSctpTransport`, `RTCDTMFSender`, `RTCCertificate`, `RTCIceCandidate`, `RTCSessionDescription`, with every method, attribute, event and dictionary
* [WebRTC Extensions](https://w3c.github.io/webrtc-extensions/): standalone `RTCIceTransport`, RTP header encryption, and more
* [WebRTC Statistics](https://w3c.github.io/webrtc-stats/): 19 typed stats objects in `RTCStatsReport`
* [WebRTC Encoded Transform](https://w3c.github.io/webrtc-encoded-transform/): `RTCRtpScriptTransform`, `RTCEncodedVideoFrame`, `RTCEncodedAudioFrame`, and SFrame (RFC 9605)
* [Media Capture and Streams](https://w3c.github.io/mediacapture-main/): `MediaStream`, `MediaStreamTrack` with constraints, settings and capabilities, and `MediaDevices` with a synthetic camera and microphone
* [MediaStreamTrack Insertable Media Processing](https://w3c.github.io/mediacapture-transform/): `MediaStreamTrackProcessor`, `VideoTrackGenerator`, and `MediaStreamTrackGenerator`
* [WebCodecs](https://w3c.github.io/webcodecs/): `VideoFrame` and `AudioData`
* [Streams](https://streams.spec.whatwg.org/): `ReadableStream`, `WritableStream` and `TransformStream`, with piping and async iteration

In numbers: 229 public classes, 50 enums with the string values of the specifications, 18 exceptions named after their `DOMException`, and the camelCase names of the specifications next to the snake_case ones.

* Migrate to prebuilt libwebrtc M152, scikit-build-core and single cibuildwheel CI by [@MarshalX](https://github.com/MarshalX) in [#191](https://github.com/MarshalX/python-webrtc/pull/191)
* Split wheel builds per Python version and cache libwebrtc by [@MarshalX](https://github.com/MarshalX) in [#196](https://github.com/MarshalX/python-webrtc/pull/196)
* Add Linux aarch64 wheels by [@MarshalX](https://github.com/MarshalX) in [#207](https://github.com/MarshalX/python-webrtc/pull/207)
* Support free-threaded Python with `cp314t` and `cp315t` wheels, add CPython 3.15 by [@MarshalX](https://github.com/MarshalX) in [#232](https://github.com/MarshalX/python-webrtc/pull/232)
* Implement WebRTC spec APIs and event ordering for WPT by [@MarshalX](https://github.com/MarshalX) in [#195](https://github.com/MarshalX/python-webrtc/pull/195)
* Add MediaStreamTrackProcessor, track generators and WebCodecs frames by [@MarshalX](https://github.com/MarshalX) in [#197](https://github.com/MarshalX/python-webrtc/pull/197)
* Align WebIDL dictionaries with the spec as typed models by [@MarshalX](https://github.com/MarshalX) in [#212](https://github.com/MarshalX/python-webrtc/pull/212)
* Align the public API with the WPT WebIDL by [@MarshalX](https://github.com/MarshalX) in [#214](https://github.com/MarshalX/python-webrtc/pull/214)
* Type event handlers per event, add listener management methods by [@MarshalX](https://github.com/MarshalX) in [#215](https://github.com/MarshalX/python-webrtc/pull/215)
* Add H.264 through Cisco's OpenH264 binary, downloaded on request by [@MarshalX](https://github.com/MarshalX) in [#218](https://github.com/MarshalX/python-webrtc/pull/218)
* Add H.264 on macOS through VideoToolbox, offered by default by [@MarshalX](https://github.com/MarshalX) in [#219](https://github.com/MarshalX/python-webrtc/pull/219)
* Encode H.264 with our own VideoToolbox session: AutoLevel, no rate freeze, High for Chrome by [@MarshalX](https://github.com/MarshalX) in [#233](https://github.com/MarshalX/python-webrtc/pull/233)
* Match browsers on SDP munging, connection states, `setParameters` and close by [@MarshalX](https://github.com/MarshalX) in [#227](https://github.com/MarshalX/python-webrtc/pull/227)
* Replace `to_async` with `call_native`, drop its timeout by [@MarshalX](https://github.com/MarshalX) in [#206](https://github.com/MarshalX/python-webrtc/pull/206)
* Add the OpenAI GPT-Live voice chat example by [@MarshalX](https://github.com/MarshalX) in [#198](https://github.com/MarshalX/python-webrtc/pull/198)
* Add field trials, connect the GPT-Live example with WARP, skip loopback candidates by [@MarshalX](https://github.com/MarshalX) in [#225](https://github.com/MarshalX/python-webrtc/pull/225)
* Add the Janus streaming example by [@MarshalX](https://github.com/MarshalX) in [#205](https://github.com/MarshalX/python-webrtc/pull/205)
* Play Janus streams in stereo by munging the Opus answer by [@MarshalX](https://github.com/MarshalX) in [#234](https://github.com/MarshalX/python-webrtc/pull/234)
* Rework the docs website with guides, examples and the API reference by [@MarshalX](https://github.com/MarshalX) in [#217](https://github.com/MarshalX/python-webrtc/pull/217)
* Rewrite the API docs with MDN links by [@MarshalX](https://github.com/MarshalX) in [#221](https://github.com/MarshalX/python-webrtc/pull/221)
* Run original web-platform-tests through a PythonMonkey shim by [@MarshalX](https://github.com/MarshalX) in [#193](https://github.com/MarshalX/python-webrtc/pull/193)
* Sync tests with web-platform-tests by [@MarshalX](https://github.com/MarshalX) in [#192](https://github.com/MarshalX/python-webrtc/pull/192)
* Compare the public API with the WPT WebIDL by [@MarshalX](https://github.com/MarshalX) in [#211](https://github.com/MarshalX/python-webrtc/pull/211)
* Add Atheris fuzz targets, fix findings by [@MarshalX](https://github.com/MarshalX) in [#204](https://github.com/MarshalX/python-webrtc/pull/204)
* Add strict clang-format and clang-tidy, fix all findings by [@MarshalX](https://github.com/MarshalX) in [#203](https://github.com/MarshalX/python-webrtc/pull/203)
* Enable all ruff rules, fix findings by [@MarshalX](https://github.com/MarshalX) in [#210](https://github.com/MarshalX/python-webrtc/pull/210)
* Type check with Pyrefly at full strictness, fix findings by [@MarshalX](https://github.com/MarshalX) in [#213](https://github.com/MarshalX/python-webrtc/pull/213)
* Run tests on GitHub Actions by [@MarshalX](https://github.com/MarshalX) in [#187](https://github.com/MarshalX/python-webrtc/pull/187)
* Build on Ubuntu 22.04 in CI by [@MarshalX](https://github.com/MarshalX) in [#189](https://github.com/MarshalX/python-webrtc/pull/189)
* Make CI wheel builds and PyPI publish safe to retry by [@MarshalX](https://github.com/MarshalX) in [#226](https://github.com/MarshalX/python-webrtc/pull/226)
* Retry and cache CI downloads, build the sdist in each wheel job by [@MarshalX](https://github.com/MarshalX) in [#230](https://github.com/MarshalX/python-webrtc/pull/230)
* Run isolated tests as functions instead of code strings by [@MarshalX](https://github.com/MarshalX) in [#228](https://github.com/MarshalX/python-webrtc/pull/228)
* Add an unattended bug hunt with stacks, crash triage and C++/Python coverage by [@MarshalX](https://github.com/MarshalX) in [#231](https://github.com/MarshalX/python-webrtc/pull/231)
* Update the licence holder and headers, rebuild third-party licences for M152 by [@MarshalX](https://github.com/MarshalX) in [#220](https://github.com/MarshalX/python-webrtc/pull/220)
* Fix wrapper ownership: shared_ptr lifetimes, no factory leaks or dangling observers by [@MarshalX](https://github.com/MarshalX) in [#194](https://github.com/MarshalX/python-webrtc/pull/194)
* Fix the GC deadlock by releasing wrappers off libwebrtc threads by [@MarshalX](https://github.com/MarshalX) in [#199](https://github.com/MarshalX/python-webrtc/pull/199)
* Fix deadlocks, leaks and crashes found by sanitizers and chaos tests by [@MarshalX](https://github.com/MarshalX) in [#200](https://github.com/MarshalX/python-webrtc/pull/200)
* Fix `set_parameters` hanging when libwebrtc drops the callback by [@MarshalX](https://github.com/MarshalX) in [#208](https://github.com/MarshalX/python-webrtc/pull/208)
* Fix sender and receiver leaks by releasing handlers of ended tracks by [@MarshalX](https://github.com/MarshalX) in [#216](https://github.com/MarshalX/python-webrtc/pull/216)
* Fix spec bugs found by a stricter WPT by [@MarshalX](https://github.com/MarshalX) in [#222](https://github.com/MarshalX/python-webrtc/pull/222)
* Fix callback crashes, exit hangs and thread churn in the native layer by [@MarshalX](https://github.com/MarshalX) in [#223](https://github.com/MarshalX/python-webrtc/pull/223)
* Fix stream, track and event-loop bugs, and a wrapper deadlock by [@MarshalX](https://github.com/MarshalX) in [#224](https://github.com/MarshalX/python-webrtc/pull/224)
* Release tasks stranded by a closed test loop by [@MarshalX](https://github.com/MarshalX) in [#229](https://github.com/MarshalX/python-webrtc/pull/229)
* Rebuild object lifetime: unreferenced connections, channels and live tracks stay alive while they have handlers or pending work, native threads never run Python, wrappers take no attributes by [@MarshalX](https://github.com/MarshalX) in [#232](https://github.com/MarshalX/python-webrtc/pull/232)
* Fire `ended` on remote tracks when a connection closes, keep a failed `RTCIceTransport` for an ICE restart by [@MarshalX](https://github.com/MarshalX) in [#232](https://github.com/MarshalX/python-webrtc/pull/232)
* Fix a cancelled operation of a connection breaking the operations queued before and after it by [@MarshalX](https://github.com/MarshalX) in [#217](https://github.com/MarshalX/python-webrtc/pull/217)
* Fix the docs build with the current `sphinx-favicon` by [@MarshalX](https://github.com/MarshalX) in [#217](https://github.com/MarshalX/python-webrtc/pull/217), closes [#186](https://github.com/MarshalX/python-webrtc/issues/186)

## Version 0.0.0.dev9

**03.03.2022**

* Add `RTCDtlsTransport` and `RTCPeerConnection.add_transceiver`, with `RtpEncodingParameters`, `RtpTransceiverInit` and `MediaType`
* `transport` of `RTCRtpSender` and `RTCRtpReceiver`
* `MediaStreamTrack.kind` is a `MediaType`

## Version 0.0.0.dev8

**02.03.2022**

* Add `RTCRtpTransceiver`, `RTCRtpReceiver` and `RTCIceTransport`
* `get_transceivers`, `get_senders` and `get_receivers` of `RTCPeerConnection`
* Unified Plan is the default SDP semantics

## Version 0.0.0.dev7

**26.02.2022**

* Fix a segfault of the `MediaStream` from `get_user_media`
* Compare Python wrappers by their native objects
* Add the test suite with pytest

## Version 0.0.0.dev6

**10.02.2022**

* Bind `RTCError`, `SdpParseError` and the common exceptions; failed async calls raise them
* Fix a segfault in `RTCPeerConnection.close`
* Add the security policy

## Version 0.0.0.dev5

**09.02.2022**

* Fix a segfault of `RTCSessionDescription` (double destruction)
* Publish the sdist, include third-party licences in the package

## Version 0.0.0.dev4

**06.02.2022**

* Keep one Python wrapper per native object, which fixes many segfaults and bus errors
* Fix `MediaStream` pointers and the creation of `RTCRtpSender`
* Docs: favicons, OpenGraph, keyboard navigation and mobile layout

## Version 0.0.0.dev3

**03.02.2022**

* Docs on Read the Docs, a README with the logo

## Version 0.0.0.dev2

**03.02.2022**

* `RTCPeerConnection` with `create_offer`, `create_answer`, `set_local_description`, `set_remote_description`, `add_track` and `close`
* `MediaStream`, `MediaStreamTrack` and `get_user_media`
* `RTCRtpSender`, and `RTCAudioSource` to send PCM from Python
* The pure Python `webrtc` module over the native `wrtc`, with docs
* Wheels for Linux, macOS (Intel and Apple Silicon) and Windows

## Version 0.0.0.dev1

**03.01.2022**

* The first upload: the package skeleton
