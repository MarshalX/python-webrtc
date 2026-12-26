---
description: "Show OpenAI GPT-Live your camera or screen from Python over WebRTC while you talk to it from the terminal."
---

# Video chat with OpenAI GPT-Live

Shows the model your camera while you talk to it, with live transcripts in the terminal. It needs no server, only an API
key. The model sees the video and answers with its voice.

```bash
OPENAI_API_KEY=sk-... uv run https://raw.githubusercontent.com/MarshalX/python-webrtc/main/examples/openai_live_video.py
```

`--screen` shows the main screen instead of the camera, all of it, so close what the model shouldn't see. With
headphones, add `--barge-in` to interrupt the model. It needs Python 3.12 or newer, and on Linux the screen is captured
from X11.

As in the [voice call](openai_live.md), the model delegates what it can't answer itself to a second model with web
search, billed separately.

## How the video is sent

- [PyAV](https://pyav.basswood-io.com/) opens the camera or the screen as a video stream, at 30 frames a second for the
  screen. Its frames become {obj}`~webrtc.VideoFrame` objects, written to a
  {obj}`~webrtc.VideoTrackGenerator`. Its track is negotiated in the first offer, as OpenAI's
  [guide](https://developers.openai.com/api/docs/guides/voice-webrtc?api=live#share-video) asks.
- The frames are scaled down to at most 1280 pixels wide or high. GPT-Live picks the ones it looks at from the stream
  and resizes them itself.
- The track's {attr}`~webrtc.MediaStreamTrack.content_hint` is `detail`: on a slow network, the video loses frames and
  keeps its resolution, so text on the screen stays readable.
- GPT-Live takes H.264. macOS has an encoder, and elsewhere the example downloads Cisco's OpenH264 once, unless
  `--no-openh264` is passed. See [H.264](../guides/h264.md).

For a voice call without video, see [](openai_live.md).

```{literalinclude} ../../../examples/openai_live_video.py
:language: python
:caption: examples/openai_live_video.py
```
