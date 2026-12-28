#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Writing media at the pace of real time."""

from __future__ import annotations

import asyncio


async def sleep_until(when: float) -> None:
    """Sleeps until a time of the running loop, if it's still ahead."""
    await asyncio.sleep(max(0.0, when - asyncio.get_running_loop().time()))
