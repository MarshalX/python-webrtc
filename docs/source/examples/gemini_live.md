---
description: "A Gemini Live voice agent in the browser with live transcripts, through a Python WebRTC server that keeps the API key."
---

# Voice agent with Gemini Live

Talks to Gemini from a browser page, with live transcripts, through a Python server in the middle:

```text
browser  <-- WebRTC -->  Python server  <-- WebSocket -->  Gemini Live API
```

The server reads the microphone with a {obj}`~webrtc.MediaStreamTrackProcessor`, streams it to Gemini as 16 kHz PCM,
and writes Gemini's 24 kHz answer to a {obj}`~webrtc.MediaStreamTrackGenerator`. When you talk over Gemini, it drops
the rest of the answer.

## Why a server in the middle

A page can also connect to Gemini directly over WebRTC, with a short-lived token from your server, through Google's
[Live Interactions API](https://aistudio.google.com/docs/live-api/live-interactions). That's less code when the server
has no part in the conversation. This example keeps the server in the middle:

- The API key stays on the server, which sees every message and can add tools, logging or limits.
- The server can record the audio, change it, or switch to another model, and the page stays the same.
- The browser still gets WebRTC's echo cancellation, jitter buffer and NAT traversal.

To talk to Gemini from Python directly over WebRTC, see [](gemini_live_terminal.md).

## Running it

Get a key in [Google AI Studio](https://aistudio.google.com/apikey). The free tier works, but Google uses what you send
on it to improve its products. See [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing).

```bash
GEMINI_API_KEY=... uv run https://raw.githubusercontent.com/MarshalX/python-webrtc/main/examples/gemini_live.py
```

Open <http://localhost:8080> and press Talk. Anyone who can open the page talks on your key, so the server listens on
localhost.

```{literalinclude} ../../../examples/gemini_live.py
:language: python
:caption: examples/gemini_live.py
```
