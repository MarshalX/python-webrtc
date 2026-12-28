#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Leaves out the tests without the pipecat extra: skipping them would fail a run of this directory alone."""

from __future__ import annotations

from importlib.util import find_spec

if find_spec('pipecat') is None:
    collect_ignore_glob = ['test_*.py']
