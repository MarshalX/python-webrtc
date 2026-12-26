---
description: "Talk to Gemini Live from Python over WebRTC, with your microphone, speakers and live transcripts in the terminal."
---

# Voice chat with Gemini Live

Talks to Gemini through your microphone and speakers, with live transcripts in the terminal. It connects to Google
directly over WebRTC and needs no server, only an API key from [Google AI Studio](https://aistudio.google.com/apikey).

```bash
GEMINI_API_KEY=... uv run https://raw.githubusercontent.com/MarshalX/python-webrtc/main/examples/gemini_live_terminal.py
```

With headphones, add `--barge-in` to interrupt Gemini. `--model gemini-live-duplex-1` picks the model that listens while
it speaks.

## How it connects

It uses Google's [Live Interactions API](https://aistudio.google.com/docs/live-api/live-interactions):

1. It creates an interaction with the model, the voice and the instructions.
2. It posts its SDP offer to the interaction and gets the answer. The offer goes out at once, without ICE candidates:
   Google's server is reachable at a public address and learns the client's from the connectivity checks.
3. The voices travel as audio tracks, and transcripts and other events as JSON over the `events` data channel.

Google closes long connections from time to time and warns about it first. The example then connects to the same
interaction again, and the conversation goes on.

To talk to Gemini from a browser page through your own server, see [](gemini_live.md).

```{literalinclude} ../../../examples/gemini_live_terminal.py
:language: python
:caption: examples/gemini_live_terminal.py
```
