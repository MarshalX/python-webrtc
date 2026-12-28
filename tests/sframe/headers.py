#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The headers of SFrame ciphertexts."""

from __future__ import annotations

from typing import TYPE_CHECKING

import wrtc

if TYPE_CHECKING:
    from typing_extensions import Buffer


def parsed_header(ciphertext: Buffer) -> tuple[int, int, int]:
    """The key id, the counter and the size of the SFrame header of a ciphertext."""
    header = wrtc._sframeParseHeader(ciphertext)
    assert header is not None
    return header
