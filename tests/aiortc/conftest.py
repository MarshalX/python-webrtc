#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Leaves out the tests without the aiortc extra: skipping them would fail a run of this directory alone."""

from __future__ import annotations

from importlib.util import find_spec

AIORTC_EXTRA = ('av', 'pyee')

if any(find_spec(module) is None for module in AIORTC_EXTRA):
    collect_ignore_glob = ['test_*.py']
