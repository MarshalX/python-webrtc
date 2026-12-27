#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The states of streams."""

from __future__ import annotations

import enum


class ReadableState(enum.Enum):
    """Where a readable stream is in its life."""

    readable = 'readable'
    """It has chunks to read, or may still get some."""

    closed = 'closed'
    """Every chunk was read, or it was canceled."""

    errored = 'errored'
    """It failed, and every read raises the error."""


class WritableState(enum.Enum):
    """Where a writable stream is in its life."""

    writable = 'writable'
    """It takes chunks, until it is asked to close."""

    erroring = 'erroring'
    """It failed, but the write in progress isn't done."""

    closed = 'closed'
    """Every chunk was written."""

    errored = 'errored'
    """It failed, and every write raises the error."""
