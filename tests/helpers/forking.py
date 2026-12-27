#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Tests that fork; without the library, for those that import it themselves."""

from __future__ import annotations

import os
import warnings

import pytest

forks = pytest.mark.skipif(not hasattr(os, 'fork'), reason='no fork')


def allow_fork_with_threads() -> None:
    # cpython: from 3.12 on, os.fork() warns in a process that has threads
    warnings.simplefilter('ignore', DeprecationWarning)
