#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The errors of an object that can't be used on the running event loop."""

from __future__ import annotations

from typing import NoReturn

from webrtc.exceptions import InvalidStateError


def refuse_another_loop(owned: str) -> NoReturn:
    """Raises for what ``owned`` names, whose loop is open.

    Raises:
        InvalidStateError: Always.
    """
    msg = (
        f'{owned} belongs to the event loop that used it first, which is still open. Use it from that loop, for '
        'example with asyncio.run_coroutine_threadsafe(), or close that loop first'
    )
    raise InvalidStateError(msg)


def refuse_at_exit() -> NoReturn:
    """Raises once the exit released every loop, so nothing can be bound or settled.

    Raises:
        InvalidStateError: Always.
    """
    msg = 'The interpreter is exiting'
    raise InvalidStateError(msg)
