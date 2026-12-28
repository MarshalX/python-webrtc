---
description: "Create an RTCPeerConnection in Python, exchange SDP and ICE candidates over your signalling, and follow its states and stats."
---

# Connections

{obj}`~webrtc.RTCPeerConnection` is one end of a connection. Each end describes itself in an SDP description, and
the two exchange their descriptions and ICE candidates over a signalling channel the application provides.

## Configuration

A connection takes an {obj}`~webrtc.RTCConfiguration`. To connect across NATs, give it STUN and TURN servers:

```python
config = webrtc.RTCConfiguration(
    ice_servers=[
        webrtc.RTCIceServer(urls='stun:stun.l.google.com:19302'),
        webrtc.RTCIceServer(urls='turn:turn.example.com:3478', username='user', credential='secret'),
    ],
)
pc = webrtc.RTCPeerConnection(config)
```

Dictionaries of the specification are typed dataclasses, with the names in snake_case. Methods take these classes
in place of plain dicts, so a misspelled member raises an error where it's written. See {mdn}`RTCPeerConnection`.

## Signalling

The side that starts creates an offer, the other one answers:

```python
# the caller
offer = await pc.create_offer()
await pc.set_local_description(offer)
await signaling.send(offer)

# the callee
await pc.set_remote_description(offer)
answer = await pc.create_answer()
await pc.set_local_description(answer)
await signaling.send(answer)

# the caller again
await pc.set_remote_description(answer)
```

`signaling` stands for your own channel. Descriptions are {obj}`~webrtc.RTCSessionDescriptionInit` objects with a
`type` and an `sdp`, which is all a channel has to carry.

Candidates are gathered after `set_local_description`, and trickle in the `icecandidate` event. Send each one to the
other side, which adds it with {meth}`~webrtc.RTCPeerConnection.add_ice_candidate`. The last event has no candidate,
which means gathering is complete. See {mdn}`RTCPeerConnection/icecandidate_event`.

```python
@pc.on('icecandidate')
async def on_candidate(event):
    if event.candidate is not None:
        await signaling.send(event.candidate.to_json())
```

To skip trickling, send `pc.local_description` once the candidates you need have arrived: it includes them. Don't wait
for `ice_gathering_state` to be `'complete'`: with a STUN server, an address that can't reach it, like a VPN's, holds
gathering open for about 40 seconds. Stop at the first `srflx` candidate, or after a short pause with no new ones.

## Peers on one machine

Like the browsers, connections skip the loopback interface. Where peers on one machine can only reach each other
through it, like on a Mac without Local Network permission, allow it before the first connection:

```python
webrtc.allow_loopback()  # or WRTC_ALLOW_LOOPBACK=1
```

## Clients without UDP

Without UDP and TURN, a client can reach a server over TCP if the server listens. Set `tcp_listen` on the server
only:

```python
config = webrtc.RTCConfiguration(tcp_listen=True, port_range=(40000, 40099))
```

Passive candidates carry the server's own address, and STUN doesn't map TCP, so clients must reach that address
directly: a public address, or `--network host` in Docker. Publishing ports on Docker's bridge network isn't enough.
Each connection listens on its own port, so size `port_range` for your connections, and open it for TCP in the
firewall. Leave it off on clients: when both ends listen, every TCP port pairs with every remote one.

## States

The state of a connection is in {attr}`~webrtc.RTCPeerConnection.connection_state`, and each change fires
`connectionstatechange` (see {mdn}`RTCPeerConnection/connectionState`):

```python
@pc.on('connectionstatechange')
def on_state(_event):
    if pc.connection_state == 'failed':
        pc.close()
```

To survive a change of network, restart ICE first, and give up if that doesn't help. The restart negotiates again, so
it needs the peer to answer over your signalling channel:

```python
SECONDS_TO_RECONNECT = 10
restarts = 0

@pc.on('connectionstatechange')
async def on_state(_event):
    global restarts
    if pc.connection_state == 'connected':
        restarts = 0
    if pc.connection_state != 'failed':
        return
    if restarts > 0:
        pc.close()
        return

    restarts += 1
    pc.restart_ice()
    await asyncio.sleep(SECONDS_TO_RECONNECT)
    if pc.connection_state != 'connected':
        pc.close()
```

Enums are strings: `pc.connection_state == webrtc.RTCPeerConnectionState.connected` and
`pc.connection_state == 'connected'` are the same check.

## Stats

{meth}`~webrtc.RTCPeerConnection.get_stats` returns an {obj}`~webrtc.RTCStatsReport`, a mapping of ids to typed
stats objects (see {mdn}`RTCStatsReport`):

```python
report = await pc.get_stats()
for stats in report.values():
    if stats.type == 'candidate-pair' and stats.nominated:
        print('round trip time:', stats.current_round_trip_time)
```

## Closing

{meth}`~webrtc.RTCPeerConnection.close` stops the transports and the media at once: its transceivers read stopped
right away, and remote tracks end with their `ended` event. A closed connection can't be reused, so create a new one
to connect again.

Calls pending when the connection closes are cancelled: they raise {obj}`asyncio.CancelledError`.

An open connection holds sockets and memory. If its peer vanishes, it becomes `'failed'` but stays open, even when
nothing references it (see [Events](events.md)), so close it. A server that forgets to runs out of file descriptors,
and then new connections never connect. `async with` closes a connection even after an error:

```python
async with webrtc.RTCPeerConnection() as pc:
    ...
```

A forgotten connection emits a {obj}`ResourceWarning` once its event loop closed and it's garbage collected. Python hides
these by default: run with `python -X dev` to see them. A connection that lives until the interpreter exits emits none.
