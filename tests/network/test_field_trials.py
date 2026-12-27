#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Field trials, and WARP's SNAP and SPED."""

from __future__ import annotations

import asyncio
import multiprocessing
import multiprocessing.context
import os
import subprocess
import sys
from typing import TYPE_CHECKING, cast

import pytest

import webrtc
import wrtc
from tests.helpers.isolation import isolated
from tests.helpers.negotiation import connect
from tests.helpers.process import ROOT
from tests.helpers.timing import seconds
from tests.helpers.udp_relay import UdpRelay
from tests.helpers.waiting import wait_for_event, wait_until

if TYPE_CHECKING:
    from multiprocessing.connection import Connection, PipeConnection

    from typing_extensions import TypeAlias

    Pipe: TypeAlias = Connection | PipeConnection

SNAP = {'WebRTC-Sctp-Snap': 'Enabled'}
SPED = {'WebRTC-IceHandshakeDtls': 'Enabled'}
WARP = SNAP | SPED
TLS_VERSION_OF_DTLS_1_3 = 'FEFC'


@isolated
def test_trials_are_a_mapping_in_the_order_they_are_set() -> None:
    webrtc.field_trials['WebRTC-Sctp-Snap'] = 'Enabled'
    webrtc.field_trials.update([('WebRTC-IceHandshakeDtls', 'Enabled')], **{'WebRTC-Foo': 'Group1'})

    assert webrtc.field_trials['WebRTC-Sctp-Snap'] == 'Enabled'
    assert list(webrtc.field_trials) == ['WebRTC-Sctp-Snap', 'WebRTC-IceHandshakeDtls', 'WebRTC-Foo']
    assert webrtc.fieldTrials is webrtc.field_trials


@isolated
def test_a_deleted_trial_is_gone_and_a_missing_one_is_a_key_error() -> None:
    webrtc.field_trials.update(WARP)

    del webrtc.field_trials['WebRTC-Sctp-Snap']
    assert dict(webrtc.field_trials) == SPED

    assert webrtc.field_trials.pop('WebRTC-IceHandshakeDtls') == 'Enabled'
    assert len(webrtc.field_trials) == 0

    with pytest.raises(KeyError):
        del webrtc.field_trials['WebRTC-Sctp-Snap']


@isolated
def test_clear_removes_every_trial() -> None:
    webrtc.field_trials.update(WARP)
    webrtc.field_trials.clear()

    assert dict(webrtc.field_trials) == {}


@isolated
def test_str_is_the_trial_string_of_the_engine() -> None:
    webrtc.field_trials.update(WARP)

    assert str(webrtc.field_trials) == 'WebRTC-Sctp-Snap/Enabled/WebRTC-IceHandshakeDtls/Enabled/'
    assert repr(webrtc.field_trials) == f'FieldTrials({WARP!r})'


@isolated
@pytest.mark.parametrize(
    ('name', 'group', 'error'),
    [
        (1, 'Enabled', TypeError),
        ('WebRTC-Foo', None, TypeError),
        ('', 'Enabled', ValueError),
        ('WebRTC-Foo', '', ValueError),
        ('WebRTC/Foo', 'Enabled', ValueError),
        ('WebRTC-Foo', 'Enabled/', ValueError),
    ],
)
def test_an_invalid_trial_changes_nothing(name: str, group: str, error: type[Exception]) -> None:
    webrtc.field_trials.update(SNAP)

    with pytest.raises(error):
        webrtc.field_trials[name] = group
    with pytest.raises(error):
        webrtc.field_trials.update({'WebRTC-Bar': 'Enabled', name: group})

    assert dict(webrtc.field_trials) == SNAP


@isolated
@pytest.mark.parametrize(
    'trials',
    ['WebRTC-Foo', 'WebRTC-Foo/', 'WebRTC-Foo//', '/Enabled/', 'WebRTC-Foo/Enabled/WebRTC-Foo/Disabled/'],
)
def test_engine_rejects_malformed_trials(trials: str) -> None:
    """Past the checks of the public mapping, a name without a group, an empty part or a repeated name is refused."""
    with pytest.raises(ValueError, match='Invalid field trials'):
        wrtc._set_field_trials(trials)


@isolated
def test_fixed_once_a_connection_is_created() -> None:
    webrtc.field_trials.update(SNAP)
    webrtc.RTCPeerConnection().close()

    with pytest.raises(webrtc.InvalidStateError):
        webrtc.field_trials.update(SPED)
    with pytest.raises(webrtc.InvalidStateError):
        webrtc.field_trials.clear()

    assert dict(webrtc.field_trials) == SNAP


@isolated
def test_fixed_once_an_ice_transport_is_created() -> None:
    webrtc.RTCIceTransport().stop()

    with pytest.raises(webrtc.InvalidStateError):
        webrtc.field_trials.update(SNAP)


@isolated
def _trials_at_start() -> dict[str, str]:
    return dict(webrtc.field_trials)


def test_trials_of_the_environment_are_set_at_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('WRTC_FIELD_TRIALS', 'WebRTC-Sctp-Snap/Enabled/WebRTC-Foo/Group1/')

    assert _trials_at_start() == {'WebRTC-Sctp-Snap': 'Enabled', 'WebRTC-Foo': 'Group1'}


@pytest.mark.parametrize(
    'value',
    ['WebRTC-Foo', 'WebRTC-Foo/Enabled', 'WebRTC-Foo/', '/Enabled/', 'WebRTC-Foo//', 'WebRTC-Foo/A/WebRTC-Foo/B/'],
)
def test_a_malformed_environment_variable_fails_the_import(value: str) -> None:
    result = subprocess.run(
        [sys.executable, '-c', 'import webrtc'],
        capture_output=True,
        text=True,
        timeout=seconds(60),
        cwd=ROOT,
        env={**os.environ, 'WRTC_FIELD_TRIALS': value, 'PYTHON_COLORS': '0'},
        check=False,
    )

    assert result.returncode != 0
    assert 'ValueError: Invalid WRTC_FIELD_TRIALS' in result.stderr


async def _tls_version() -> str | None:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    caller.create_data_channel('channel')
    await connect(caller, callee)

    stats = await caller.get_stats()
    caller.close()
    callee.close()
    return next(s.tls_version for s in stats.values() if isinstance(s, webrtc.RTCTransportStats))


@isolated
def test_connections_use_dtls_13_by_default() -> None:
    assert asyncio.run(_tls_version()) == TLS_VERSION_OF_DTLS_1_3


async def _offer() -> str:
    pc = webrtc.RTCPeerConnection()
    pc.create_data_channel('channel')
    await pc.set_local_description()

    assert pc.local_description is not None
    sdp = pc.local_description.sdp
    pc.close()
    return sdp


@isolated
def _offer_with(trials: dict[str, str]) -> str:
    webrtc.field_trials.update(trials)
    return asyncio.run(_offer())


@pytest.mark.parametrize(('trials', 'offered'), [({}, False), (SNAP, True)])
def test_snap_offers_the_sctp_init(trials: dict[str, str], *, offered: bool) -> None:
    assert ('a=sctp-init:' in _offer_with(trials)) is offered


async def _gathered(pc: webrtc.RTCPeerConnection) -> str:
    await wait_until(lambda: pc.ice_gathering_state == webrtc.RTCIceGatheringState.complete, 'ICE gathering')
    assert pc.local_description is not None
    return pc.local_description.sdp


async def _announced_by_offering_over(pipe: Pipe, pc: webrtc.RTCPeerConnection) -> webrtc.RTCDataChannel:
    channel = pc.create_data_channel('announced')
    await pc.set_local_description()
    pipe.send(await _gathered(pc))

    answer: str = await asyncio.to_thread(pipe.recv)
    await pc.set_remote_description(webrtc.RTCSessionDescriptionInit('answer', answer))
    return channel


async def _announced_by_answering_over(pipe: Pipe, pc: webrtc.RTCPeerConnection) -> webrtc.RTCDataChannel:
    announced = wait_for_event(pc, 'datachannel')
    offer: str = await asyncio.to_thread(pipe.recv)
    await pc.set_remote_description(webrtc.RTCSessionDescriptionInit('offer', offer))

    await pc.set_local_description()
    pipe.send(await _gathered(pc))
    return cast('webrtc.RTCDataChannelEvent', await announced).channel


async def _talk(pipe: Pipe, *, offerer: bool) -> None:
    pc = webrtc.RTCPeerConnection()
    channels = [pc.create_data_channel('negotiated', webrtc.RTCDataChannelInit(negotiated=True, id=4))]
    if offerer:
        channels.append(await _announced_by_offering_over(pipe, pc))
    else:
        channels.append(await _announced_by_answering_over(pipe, pc))

    for channel in channels:
        if channel.ready_state != webrtc.RTCDataChannelState.open:
            await wait_for_event(channel, 'open')

    assert pc.remote_description is not None
    sctp_init_offered = 'a=sctp-init:' in pc.remote_description.sdp
    pipe.send((sctp_init_offered, [c.ready_state for c in channels]))
    await asyncio.to_thread(pipe.recv)
    pc.close()


def _peer(pipe: Pipe, trials: dict[str, str], *, offerer: bool) -> None:
    webrtc.field_trials.update(trials)
    asyncio.run(_talk(pipe, offerer=offerer))


def _receive(pipe: Pipe) -> object:
    assert pipe.poll(30), 'the peer stopped answering'
    return pipe.recv()


def _interop(offerer_trials: dict[str, str], answerer_trials: dict[str, str]) -> list[object]:
    pipes: list[Pipe] = []
    peers: list[multiprocessing.context.SpawnProcess] = []
    for trials, offerer in ((offerer_trials, True), (answerer_trials, False)):
        ours, theirs = multiprocessing.Pipe()
        peer = multiprocessing.context.SpawnProcess(target=_peer, args=(theirs, trials), kwargs={'offerer': offerer})
        peer.start()
        pipes.append(ours)
        peers.append(peer)

    offerer_pipe, answerer_pipe = pipes
    try:
        answerer_pipe.send(_receive(offerer_pipe))
        offerer_pipe.send(_receive(answerer_pipe))
        results = [_receive(pipe) for pipe in pipes]

        for pipe in pipes:
            pipe.send('done')
        for peer in peers:
            peer.join(seconds(30))
            assert peer.exitcode == 0
    finally:
        for peer in peers:
            peer.kill()
    return results


@pytest.mark.parametrize('trials', [SNAP, SPED, WARP], ids=['snap', 'sped', 'warp'])
@pytest.mark.parametrize('side', ['both', 'offerer', 'answerer'])
def test_warp_ends_connect_with_ends_without_it(trials: dict[str, str], side: str) -> None:
    offerer_trials: dict[str, str] = {} if side == 'answerer' else trials
    answerer_trials: dict[str, str] = {} if side == 'offerer' else trials

    offerer, answerer = _interop(offerer_trials, answerer_trials)

    snap = 'WebRTC-Sctp-Snap' in trials
    assert offerer == (snap and side == 'both', ['open', 'open'])
    assert answerer == (snap and side != 'answerer', ['open', 'open'])


async def _relayed_handshakes() -> set[int]:
    caller, callee = webrtc.RTCPeerConnection(), webrtc.RTCPeerConnection()
    channel = caller.create_data_channel('channel')
    relay = UdpRelay()
    opened = wait_for_event(channel, 'open')
    await relay.connect(caller, callee)
    await opened

    caller.close()
    callee.close()
    relay.close()
    return relay.handshake_types_sent_alone


@isolated
def _handshakes_with(trials: dict[str, str]) -> set[int]:
    webrtc.field_trials.update(trials)
    return asyncio.run(_relayed_handshakes())


def test_sped_carries_the_handshake_in_stun() -> None:
    without = _handshakes_with({})

    assert without != set()
    assert _handshakes_with(SPED) < without
