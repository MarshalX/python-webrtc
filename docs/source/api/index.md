---
description: "The Python WebRTC API reference: RTCPeerConnection, data channels, tracks, streams, events, enums and exceptions, as in the W3C specifications."
---

# API reference

Everything is importable from the package itself: `webrtc.RTCPeerConnection`, `webrtc.RTCConfiguration`,
`webrtc.RTCPeerConnectionState`. The pages follow the modules the objects are defined in.

::::{grid} 1 2 2 3
:gutter: 3

:::{grid-item-card} {octicon}`plug;1em;sd-mr-1` Interfaces
:link: interfaces/index
:link-type: doc

Connections, channels, tracks, transports, senders and receivers.
:::

:::{grid-item-card} {octicon}`package;1em;sd-mr-1` Models
:link: models/index
:link-type: doc

Dictionaries, frames, event objects and stats: the values the API takes and returns.
:::

:::{grid-item-card} {octicon}`list-unordered;1em;sd-mr-1` Enums
:link: enums
:link-type: doc

The string enums of the specifications.
:::

:::{grid-item-card} {octicon}`alert;1em;sd-mr-1` Exceptions
:link: exceptions
:link-type: doc

The `DOMException` names of the specifications.
:::

:::{grid-item-card} {octicon}`bell;1em;sd-mr-1` EventTarget
:link: event_target
:link-type: doc

Registering and removing event handlers, and what they keep alive.
:::

:::{grid-item-card} {octicon}`git-merge;1em;sd-mr-1` Streams
:link: streams
:link-type: doc

The readable, writable and transform streams of media processing.
:::

:::{grid-item-card} {octicon}`video;1em;sd-mr-1` OpenH264
:link: openh264
:link-type: doc

Enabling and disabling H.264.
:::

:::{grid-item-card} {octicon}`sync;1em;sd-mr-1` Loopback
:link: loopback
:link-type: doc

Candidates on the loopback interface, for peers on one machine.
:::

::::

```{toctree}
:hidden:

interfaces/index
models/index
enums
exceptions
event_target
event
dictionary
streams
openh264
loopback
native_object
```
