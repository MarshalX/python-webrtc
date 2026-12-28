#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The keys the SFrame tests encrypt with."""

from __future__ import annotations

KEY = bytes(range(16))
OTHER_KEY = bytes(range(1, 17))
UINT64_MAX = 2**64 - 1
