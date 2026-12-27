#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""A program that has a connection until it exits: ``python -m tests.lifetime.connection_until_exit [close]``."""

from __future__ import annotations

import sys

import webrtc

connection = webrtc.RTCPeerConnection()

if 'close' in sys.argv:
    connection.close()
