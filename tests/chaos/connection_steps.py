#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Steps of connections and channels."""

from __future__ import annotations

from typing import Literal

import webrtc
from tests.chaos.pools import State
from tests.helpers.negotiation import connect
from tests.helpers.timing import seconds

SETTABLE_DIRECTIONS = list(webrtc.RTCRtpTransceiverDirection)[:4]


class ConnectionSteps(State):
    """Steps of connections and channels."""

    async def new_connection(self) -> None:
        self.connections.append(webrtc.RTCPeerConnection())

    async def close_connection(self) -> None:
        pc = self.pick(self.connections)
        if pc is not None:
            pc.close()

    async def drop_connection(self) -> None:
        self.drop(self.connections)

    async def connect_two(self) -> None:
        with self.workers_lock:
            if len(self.connections) < 2:
                return
            caller, callee = self.random.sample(self.connections, 2)
        await connect(caller, callee, timeout=seconds(5))

    async def add_track(self) -> None:
        pc = self.pick(self.connections)
        track = self.pick(self.tracks)
        if pc is not None and track is not None:
            pc.add_track(track)

    async def remove_track(self) -> None:
        picked = self.pick_sender()
        if picked is not None:
            pc, sender = picked
            pc.remove_track(sender)

    async def add_transceiver(self) -> None:
        pc = self.pick(self.connections)
        if pc is None:
            return

        transceiver = pc.add_transceiver(self.random.choice(['audio', 'video']))
        if self.random.random() < 0.3:
            transceiver.stop()
        elif self.random.random() < 0.3:
            transceiver.direction = self.random.choice(SETTABLE_DIRECTIONS)

    async def negotiate(self) -> None:
        pc = self.pick(self.connections)
        if pc is not None:
            await pc.set_local_description()

    async def create_channel(self) -> None:
        pc = self.pick(self.connections)
        if pc is None:
            return

        channel = pc.create_data_channel(f'chaos{self.random.randrange(1000)}')
        names: list[Literal['open', 'message', 'close']] = ['open', 'message', 'close']
        _ = channel.on(self.random.choice(names), self.handler())
        self.channels.append(channel)

    async def send(self) -> None:
        channel = self.pick(self.channels)
        if channel is not None:
            messages = ['text', bytes(self.random.randrange(70000)), bytearray(10)]
            channel.send(self.random.choice(messages))

    async def close_channel(self) -> None:
        channel = self.pick(self.channels)
        if channel is not None:
            channel.close()

    async def stats(self) -> None:
        pc = self.pick(self.connections)
        if pc is not None:
            await pc.get_stats()

    async def restart_ice(self) -> None:
        pc = self.pick(self.connections)
        if pc is not None:
            pc.restart_ice()

    async def handle_connection_event(self) -> None:
        pc = self.pick(self.connections)
        if pc is None:
            return

        names: list[Literal['connectionstatechange', 'icecandidate', 'track', 'datachannel']] = [
            'connectionstatechange',
            'icecandidate',
            'track',
            'datachannel',
        ]
        _ = pc.on(self.random.choice(names), self.handler())

    async def replace_track(self) -> None:
        picked = self.pick_sender()
        if picked is not None:
            _, sender = picked
            await sender.replace_track(self.pick([*self.tracks, None]))

    async def set_parameters(self) -> None:
        picked = self.pick_sender()
        if picked is None:
            return

        _, sender = picked
        parameters = sender.get_parameters()
        for encoding in parameters.encodings:
            encoding.active = self.random.random() < 0.8
            encoding.max_bitrate = self.random.choice([None, 30000, 2**31])
        await sender.set_parameters(parameters)
