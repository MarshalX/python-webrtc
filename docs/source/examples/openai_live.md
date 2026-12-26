---
description: "Talk to OpenAI GPT-Live from Python over WebRTC, with your microphone, speakers and live transcripts in the terminal."
---

# Voice chat with OpenAI GPT-Live

Talks to the model through your microphone and speakers, with live transcripts in the terminal. It needs no server, only an
API key.

```bash
OPENAI_API_KEY=sk-... uv run https://raw.githubusercontent.com/MarshalX/python-webrtc/main/examples/openai_live.py
```

What the model can't answer itself, like today's news, it delegates to a second model with web search, and tells you the
result when it's ready. OpenAI bills that model and its searches separately.

It connects with [WARP](../guides/field-trials.md#warp), which saves round trips when the call starts. `--no-warp`
connects the usual way, and `-v` logs how long each step took after the offer.

To show the model your camera or screen too, see [](openai_live_video.md).

```{literalinclude} ../../../examples/openai_live.py
:language: python
:caption: examples/openai_live.py
```
