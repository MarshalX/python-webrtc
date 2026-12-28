#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Fixtures of the lifetime tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.helpers.native_objects import collect

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def collected() -> Iterator[None]:
    """Nothing created by earlier tests may keep the default factory alive."""
    collect()
    yield
    collect()
