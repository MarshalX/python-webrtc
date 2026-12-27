#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Packets a player gives instead of frames, which the senders decode."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from av.packet import Packet
from typing_extensions import override

from tests.aiortc.test_media import close, negotiate, new_pair, next_track, received_tracks, recv_video, write_media
from webrtc.aiortc import MediaStreamTrack
from webrtc.aiortc.contrib.media import MediaPlayer

if TYPE_CHECKING:
    from pathlib import Path

    from av.frame import Frame
    from av.stream import Stream


class PassingOn(MediaStreamTrack):
    """Passes on the packets of a track, and keeps the last one."""

    kind = 'video'

    def __init__(self, source: MediaStreamTrack) -> None:
        super().__init__()
        self._source = source
        self.last: Packet[Stream] | None = None

    @override
    async def recv(self) -> Frame | Packet[Stream]:
        packet = await self._source.recv()
        assert isinstance(packet, Packet)
        self.last = packet
        return packet


@pytest.mark.asyncio
async def test_a_sender_leaves_the_decoder_of_the_stream_alone(tmp_path: Path) -> None:
    """The stream has one decoder, which the application or another sender may use at the same time."""
    path = tmp_path / 'media.webm'
    write_media(path)
    player = MediaPlayer(str(path), decode=False)
    assert player.video is not None
    packets = PassingOn(player.video)
    caller, callee = new_pair()
    tracks = received_tracks(callee)
    try:
        caller.addTrack(packets)
        await negotiate(caller, callee)
        _ = await recv_video(await next_track(tracks))

        assert packets.last is not None
        assert not packets.last.stream.codec_context.is_open
    finally:
        await close(caller, callee)
        player.video.stop()
