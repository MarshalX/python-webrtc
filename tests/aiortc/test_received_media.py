#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Received chunks as PyAV frames: their samples, channels and timestamps."""

from __future__ import annotations

import av

import webrtc
from webrtc.aiortc import _received_media  # ruff: ignore[import-private-name]


def test_audio_of_many_channels_is_stereo() -> None:
    """Six-channel audio comes out as stereo frames."""
    frames = _received_media.AvAudioConverter('stereo', 48000)
    init = webrtc.AudioDataInit(
        format='s16', sample_rate=48000, number_of_frames=480, number_of_channels=6, timestamp=0, data=bytes(5760)
    )

    converted = [frame for _ in range(4) for frame in frames.convert(webrtc.AudioData(init))]

    assert converted != []
    assert all(isinstance(f, av.AudioFrame) and (f.layout.name, f.samples) == ('stereo', 960) for f in converted)


def test_mono_audio_is_copied_to_both_channels() -> None:
    """Mono chunks, as mono Opus decodes, come out as stereo frames with the same samples in each channel."""
    frames = _received_media.AvAudioConverter('stereo', 48000)
    samples = bytes(range(256)) * 3 + bytes(192)
    init = webrtc.AudioDataInit(
        format='s16', sample_rate=48000, number_of_frames=480, number_of_channels=1, timestamp=0, data=samples
    )

    [frame] = [frame for _ in range(2) for frame in frames.convert(webrtc.AudioData(init))]

    assert isinstance(frame, av.AudioFrame)
    assert (frame.layout.name, frame.samples) == ('stereo', 960)
    interleaved = memoryview(frame.planes[0]).cast('h')
    mono = memoryview(samples).cast('h')
    assert list(interleaved[0::2]) == list(interleaved[1::2]) == list(mono) * 2


def test_audio_pts_follow_the_clock_only_across_a_cut() -> None:
    frames = _received_media.AvAudioConverter('stereo', 48000)

    def chunk(timestamp: int) -> webrtc.AudioData:
        init = webrtc.AudioDataInit(
            format='s16',
            sample_rate=48000,
            number_of_frames=480,
            number_of_channels=2,
            timestamp=timestamp,
            data=bytes(1920),
        )
        return webrtc.AudioData(init)

    contiguous = [frame.pts for timestamp in (0, 12_000, 19_000, 31_000) for frame in frames.convert(chunk(timestamp))]
    frames.drop_partial()
    after_cut = [frame.pts for timestamp in (3_000_000, 3_010_000) for frame in frames.convert(chunk(timestamp))]

    assert contiguous == [0, 960]
    assert after_cut == [3 * 48000]


def test_pts_keep_increasing_when_rtp_timestamps_start() -> None:
    """A frame without an RTP timestamp doesn't make the later ones negative."""
    timestamps = _received_media.AvVideoConverter()

    timestamps.follow_clock('capture')
    pts = [timestamps.pts_of(90_000_000)]
    timestamps.follow_clock('rtp')
    pts += [timestamps.pts_of(5000), timestamps.pts_of(8000)]

    assert pts == [0, 1, 3001]


def test_pts_keep_increasing_when_the_rtp_timestamp_wraps() -> None:
    timestamps = _received_media.AvVideoConverter()

    pts = [timestamps.pts_of(2**32 - 3000), timestamps.pts_of(0), timestamps.pts_of(3000)]

    assert pts == [0, 3000, 6000]
