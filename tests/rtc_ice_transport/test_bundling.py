#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The transports of bundled media sections: whose parameters they have, and what the ones bundled away show."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, cast

import pytest

import webrtc
from tests.helpers.negotiation import exchange_offer_answer
from tests.helpers.parking import parked
from tests.helpers.timing import seconds
from tests.helpers.waiting import wait_for_event
from tests.rtc_ice_transport.transports import PASSWORD, local_parameters

if TYPE_CHECKING:
    from collections.abc import Sequence


def credentials(parameters: webrtc.RTCIceParameters | None) -> list[str | None]:
    """The parameters without the ICE-lite flag, unknown for remote ones."""
    assert parameters is not None
    return [parameters.username_fragment, parameters.password]


def section_parameters(description: webrtc.RTCSessionDescription | None, kind: str) -> webrtc.RTCIceParameters:
    """The parameters of the first media section of a kind."""
    assert description is not None
    section = description.sdp.split(f'm={kind} ')[1]
    ufrag = re.search(r'a=ice-ufrag:(\S+)', section)
    password = re.search(r'a=ice-pwd:(\S+)', section)
    assert ufrag is not None
    assert password is not None
    return webrtc.RTCIceParameters(ufrag.group(1), password.group(1), ice_lite=False)


def without_bundle(description: webrtc.RTCSessionDescriptionInit) -> webrtc.RTCSessionDescriptionInit:
    sdp = re.sub(r'a=group:BUNDLE.*\r\n', '', description.sdp)
    return webrtc.RTCSessionDescriptionInit(description.type, sdp)


async def negotiate_unbundled(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    """Negotiates a transport for each media section."""
    offer = await caller.create_offer()
    await caller.set_local_description(offer)
    await callee.set_remote_description(without_bundle(offer))
    answer = await callee.create_answer()
    await callee.set_local_description(answer)
    await caller.set_remote_description(without_bundle(answer))


def with_own_credentials(description: webrtc.RTCSessionDescriptionInit, tag: str) -> webrtc.RTCSessionDescriptionInit:
    """Gives each media section a username fragment and a password of its own, starting with the tag and its index."""
    head, *sections = re.split(r'(?m)^(?=m=)', description.sdp)
    for index, section in enumerate(sections):
        own = re.sub(r'a=ice-ufrag:\S+', f'a=ice-ufrag:{tag}{index}uf', section)
        sections[index] = re.sub(r'a=ice-pwd:\S+', f'a=ice-pwd:{tag}{index}{PASSWORD}', own)
    return webrtc.RTCSessionDescriptionInit(description.type, head + ''.join(sections))


def with_bundles(
    description: webrtc.RTCSessionDescriptionInit, bundles: Sequence[str]
) -> webrtc.RTCSessionDescriptionInit:
    groups = ''.join(f'a=group:BUNDLE {mids}\r\n' for mids in bundles)
    head, *sections = re.split(r'(?m)^(?=m=)', without_bundle(description).sdp)
    return webrtc.RTCSessionDescriptionInit(description.type, head + groups + ''.join(sections))


async def negotiate_bundles(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, bundles: Sequence[str], *, tag: str = 'A'
) -> None:
    """Negotiates the bundles, with own credentials in each media section."""
    offer = with_bundles(with_own_credentials(await caller.create_offer(), f'{tag}o'), bundles)
    await caller.set_local_description(offer)
    await callee.set_remote_description(offer)
    answer = with_bundles(with_own_credentials(await callee.create_answer(), f'{tag}a'), bundles)
    await callee.set_local_description(answer)
    await caller.set_remote_description(answer)


def ufrags_by_mid(pc: webrtc.RTCPeerConnection) -> dict[str, tuple[str | None, str | None]]:
    """The local and the remote username fragment of each media section's ICE transport."""
    ufrags: dict[str, tuple[str | None, str | None]] = {}
    for transceiver in pc.get_transceivers():
        if transceiver.mid is None or transceiver.sender.transport is None:
            continue
        ice = transceiver.sender.transport.ice_transport
        remote = ice.get_remote_parameters()
        assert remote is not None
        ufrags[transceiver.mid] = (local_parameters(ice).username_fragment, remote.username_fragment)
    return ufrags


def update_as_any_event_does(pc: webrtc.RTCPeerConnection) -> None:
    for child in pc._kept.objects():
        child._keep()


@pytest.mark.asyncio
async def test_transport_bundled_away_shows_its_state_until_its_close_event(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    caller.add_transceiver('audio')
    video = caller.add_transceiver('video')
    await caller.set_local_description()
    transport = video.sender.transport
    assert transport is not None
    ice = transport.ice_transport
    closed = wait_for_event(ice, 'statechange')

    await callee.set_remote_description(cast('webrtc.RTCSessionDescription', caller.local_description))
    await callee.set_local_description()

    with parked('ice.closed') as point:
        answering = asyncio.ensure_future(
            caller.set_remote_description(cast('webrtc.RTCSessionDescription', callee.local_description))
        )
        await point.thread_arrives()
        assert ice.state == webrtc.RTCIceTransportState.new

        update_as_any_event_does(caller)
    await answering

    await closed
    assert ice.state == webrtc.RTCIceTransportState.closed


@pytest.mark.asyncio
async def test_transport_bundled_away_keeps_its_parameters(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    audio = caller.add_transceiver('audio')
    video = caller.add_transceiver('video')
    await caller.set_local_description()

    transport = video.sender.transport
    assert transport is not None
    assert transport is not audio.sender.transport
    parameters = transport.ice_transport.get_local_parameters()
    assert parameters is not None

    assert caller.local_description is not None
    await callee.set_remote_description(caller.local_description)
    await callee.set_local_description()
    assert callee.local_description is not None
    await caller.set_remote_description(callee.local_description)

    assert video.sender.transport is audio.sender.transport
    assert transport.ice_transport.get_local_parameters() == parameters
    assert transport.ice_transport.get_remote_parameters() is None


@pytest.mark.asyncio
async def test_transport_bundled_away_later_keeps_both_parameters(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    """Even when nothing looked at the ICE transport before."""
    caller.add_transceiver('audio')
    video = caller.add_transceiver('video')
    await negotiate_unbundled(caller, callee)
    transport = video.sender.transport
    assert transport is not None
    local = section_parameters(caller.local_description, 'video')
    remote = section_parameters(caller.remote_description, 'video')

    await exchange_offer_answer(caller, callee)

    assert video.sender.transport is not transport
    assert transport.ice_transport.get_local_parameters() == local
    assert credentials(transport.ice_transport.get_remote_parameters()) == credentials(remote)


@pytest.mark.asyncio
async def test_parameters_while_an_answer_bundles_the_transport_away(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    caller.add_transceiver('audio')
    video = caller.add_transceiver('video')
    await caller.set_local_description()
    assert video.sender.transport is not None
    ice = video.sender.transport.ice_transport
    parameters = local_parameters(ice)
    assert caller.local_description is not None
    await callee.set_remote_description(caller.local_description)
    await callee.set_local_description()
    assert callee.local_description is not None

    with parked('ice.closed') as point:
        answering = asyncio.ensure_future(caller.set_remote_description(callee.local_description))
        await point.thread_arrives()
        reading = asyncio.ensure_future(asyncio.to_thread(ice.get_local_parameters))
        done, _ = await asyncio.wait([reading], timeout=seconds(5))
    await answering

    assert done == {reading}
    assert await reading == parameters


@pytest.mark.asyncio
@pytest.mark.parametrize('end', ['sender', 'receiver'])
async def test_first_look_at_a_transport_while_an_answer_bundles_it_away(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, end: str
) -> None:
    caller.add_transceiver('audio')
    video = caller.add_transceiver('video')
    looked = video.sender if end == 'sender' else video.receiver
    await caller.set_local_description()
    assert caller.local_description is not None
    await callee.set_remote_description(caller.local_description)
    await callee.set_local_description()
    answer = callee.local_description
    assert answer is not None

    with parked('transport.read') as point:
        looking = asyncio.ensure_future(asyncio.to_thread(lambda: looked.transport))
        await point.thread_arrives()
        answering = asyncio.ensure_future(caller.set_remote_description(answer))
        await asyncio.sleep(0.3)
    transport = await looking
    await answering

    assert transport is not None
    assert transport.ice_transport.get_local_parameters() is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('bundles', [['0 1 2 3'], ['1 0 2 3'], ['1 0', '3 2'], ['2 1']])
async def test_bundled_transport_has_the_parameters_of_the_section_leading_its_group(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, bundles: list[str]
) -> None:
    for kind in ('audio', 'video', 'audio', 'video'):
        caller.add_transceiver(kind)

    await negotiate_bundles(caller, callee, bundles)

    leaders: dict[str, str] = {mid: mid for mid in '0123'}
    for bundle in bundles:
        mids = bundle.split()
        leaders.update(dict.fromkeys(mids, mids[0]))
    assert ufrags_by_mid(caller) == {mid: (f'Ao{leader}uf', f'Aa{leader}uf') for mid, leader in leaders.items()}
    assert ufrags_by_mid(callee) == {mid: (f'Aa{leader}uf', f'Ao{leader}uf') for mid, leader in leaders.items()}


@pytest.mark.asyncio
async def test_reordered_bundle_negotiated_later_has_the_parameters_of_its_leading_section(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    caller.add_transceiver('audio')
    caller.add_transceiver('video')
    await negotiate_bundles(caller, callee, [])

    await negotiate_bundles(caller, callee, ['1 0'], tag='B')

    assert ufrags_by_mid(caller) == dict.fromkeys(['0', '1'], ('Bo1uf', 'Ba1uf'))
    assert ufrags_by_mid(callee) == dict.fromkeys(['0', '1'], ('Ba1uf', 'Bo1uf'))


@pytest.mark.asyncio
async def test_reordered_bundle_without_its_rejected_first_section_has_the_parameters_of_the_next_leader(
    caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection
) -> None:
    for kind in ('audio', 'video', 'audio'):
        caller.add_transceiver(kind)
    await negotiate_bundles(caller, callee, ['0 1 2'])
    caller.get_transceivers()[0].stop()

    await negotiate_bundles(caller, callee, ['2 1'], tag='B')

    assert ufrags_by_mid(caller) == dict.fromkeys(['1', '2'], ('Bo2uf', 'Ba2uf'))
    assert ufrags_by_mid(callee) == dict.fromkeys(['1', '2'], ('Ba2uf', 'Bo2uf'))
