#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""What keeps an unreferenced object alive, and until when."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from tests.helpers.waiting import called
from tests.lifetime.alive_objects import alive_objects
from tests.lifetime.scenes import KEPT_UNTIL_THEIR_END, NEVER_KEPT, close_what_is_held
from tests.lifetime.survival import (
    are_collected_while_the_loop_runs,
    are_released_with_the_loop,
    stay_alive_while_the_loop_runs,
    survivors,
)

if TYPE_CHECKING:
    from tests.lifetime.scenes import Builder
    from tests.lifetime.survival import Tracked


def _by_name(builders: list[Builder]) -> list[object]:
    return [pytest.param(build, id=build.__name__) for build in builders]


@pytest.mark.parametrize('build', _by_name(KEPT_UNTIL_THEIR_END))
def test_an_object_in_use_is_kept_until_its_end(build: Builder) -> None:
    """Then it's collected, while its loop still runs."""
    before = alive_objects()

    async def scenario() -> list[Tracked]:
        scene = await called(build)
        assert await stay_alive_while_the_loop_runs(scene.dropped, before), survivors(scene.dropped, before)

        await called(scene.end)

        assert await are_collected_while_the_loop_runs(scene.dropped), survivors(scene.dropped, before)
        close_what_is_held(scene)
        return scene.dropped

    dropped = asyncio.run(scenario())

    assert are_released_with_the_loop(dropped, before), survivors(dropped, before)


@pytest.mark.unclosed
@pytest.mark.parametrize('build', _by_name(KEPT_UNTIL_THEIR_END))
def test_an_object_in_use_is_released_with_its_loop(build: Builder) -> None:
    before = alive_objects()

    async def scenario() -> list[Tracked]:
        return (await called(build)).dropped

    dropped = asyncio.run(scenario())

    assert are_released_with_the_loop(dropped, before), survivors(dropped, before)


@pytest.mark.parametrize('build', _by_name(NEVER_KEPT))
def test_an_object_nothing_waits_for_is_collected(build: Builder) -> None:
    """Its connection stays open meanwhile."""
    before = alive_objects()

    async def scenario() -> list[Tracked]:
        scene = await called(build)
        assert await are_collected_while_the_loop_runs(scene.dropped), survivors(scene.dropped, before)
        close_what_is_held(scene)
        return scene.dropped

    dropped = asyncio.run(scenario())

    assert are_released_with_the_loop(dropped, before), survivors(dropped, before)
