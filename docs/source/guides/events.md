---
description: "Listen to the events of WebRTC connections, channels and tracks in Python: handlers, one-shot handlers, removal and errors."
---

# Events

Connections, channels, tracks and transports fire the events of the specification. Every one of them is an
{obj}`~webrtc.EventTarget`.

## Handlers

{meth}`~webrtc.UniformEventTarget.on` registers a handler, called with the event object. It can be a
plain function or a coroutine function, and `on` works as a decorator too:

```python
@pc.on('track')
def on_track(event):
    print('new track:', event.track.kind)


@pc.on('icecandidate')
async def on_candidate(event):
    if event.candidate is not None:
        await signaling.send(event.candidate.to_json())


channel.on('message', lambda event: print(event.data))
```

The names are the ones of the specification, without the `on` prefix. A name the object doesn't fire raises
{obj}`ValueError`, which lists the names it does.

Handlers run on the event loop they were registered from, so they have to be registered from a running loop. The
native threads never run Python: they post the events to that loop, which delivers them in order. A slow handler
delays the events after it, and the media keeps flowing.

An object belongs to the first event loop that uses it, and the objects of a connection to the loop of the connection.
Handlers and awaited calls from another loop raise {obj}`webrtc.InvalidStateError` until the first one closes, and
then the object can be used from a new loop. Create a connection inside the loop that will use it: most calls, even
reading its transceivers, senders or receivers, give an unused one to the loop they run on. `close()`, `stop()`,
`off()` and `send()` can be called from any thread. To react to an event on another loop, pass it on from the handler
with {meth}`asyncio.loop.call_soon_threadsafe`.

This matters most for a monitoring thread. `await pc.get_stats()` in a loop of its own raises, or takes a connection
nobody has used yet, and then the main loop gets the error. Run the call on the loop of the connection with
{func}`asyncio.run_coroutine_threadsafe`:

```python
def monitor(pc, loop):
    stats = asyncio.run_coroutine_threadsafe(pc.get_stats(), loop)
    print(len(stats.result()), 'stats')


await asyncio.to_thread(monitor, pc, asyncio.get_running_loop())
```

## Typing handlers

Type checkers know the event class of each name, so `pc.on('track', handler)` accepts a handler that takes an
{obj}`~webrtc.RTCTrackEvent`. Two types annotate your own functions that take handlers:

- {obj}`webrtc.Handler` is a handler of any event, which takes the base class {obj}`~webrtc.Event`.
- {obj}`webrtc.AnyHandler` is every handler, whichever event class it takes. Use it for handlers you store, compare or
  remove. It can't be called or registered, since the event it needs isn't known.

```python
from webrtc import AnyHandler, Handler, RTCDataChannel, RTCPeerConnection


def watch_states(pc: RTCPeerConnection, handler: Handler) -> None:
    pc.on('connectionstatechange', handler)
    pc.on('iceconnectionstatechange', handler)


def is_listening(channel: RTCDataChannel, handler: AnyHandler) -> bool:
    return handler in channel.listeners('message')
```

## One-shot handlers

{meth}`~webrtc.UniformEventTarget.once` registers a handler that is removed after its first call. To
wait for an event inline, resolve a future from it:

```python
opened = asyncio.get_running_loop().create_future()
channel.once('open', lambda event: opened.set_result(event))
await opened
```

## Removing handlers

```python
pc.remove_listener('track', on_track)  # one handler
pc.remove_all_listeners('track')  # every handler of an event
pc.off()  # every handler of every event
```

{meth}`~webrtc.EventTarget.listeners` returns the handlers of an event, and
{meth}`~webrtc.EventTarget.event_names` the events that have some. Registering the same handler twice has no effect.

## What stays alive

An open connection that was used on an event loop stays alive even when nothing references it, with or without
handlers, until {meth}`~webrtc.RTCPeerConnection.close` or until its loop closes. So always close a connection,
dropping it isn't enough.

Its channels, transports, remote streams and transforms, and any track, stay alive from their first handler until they
end or their handlers are removed: a channel and a transport until they close, a track until it ends or is stopped.
Closing the connection ends all of them but the tracks you created. Objects without handlers aren't kept, but the
connection goes on with what they started, such as sending the data queued in a channel. A DTMF sender with handlers
stays alive until the connection closes, not only until its last tone. An ICE transport created without a connection stays alive until
{meth}`~webrtc.RTCIceTransport.stop`.

When the loop the handlers were registered on closes, they're removed, its pending calls are cancelled, and what
they kept alive is released.

A native object always returns the same Python object, so `is` works and objects can be dictionary keys. They take
no attributes; keep your state in a dictionary keyed by them.

## Errors

An exception in a handler doesn't stop the other handlers. It goes to the exception handler of the loop, which logs
it by default. Use {meth}`asyncio.loop.set_exception_handler` to handle them yourself.
