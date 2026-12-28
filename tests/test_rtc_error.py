#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""RTCError and its init."""

from __future__ import annotations

import pytest

import webrtc
from tests.helpers.typed import mistyped


def test_an_rtc_error_is_an_operation_error_with_details() -> None:
    """An RTCError is an OperationError with the details of the error."""
    error = webrtc.RTCError(webrtc.RTCErrorInit('sctp-failure', sctp_cause_code=12), 'failed')

    assert isinstance(error, webrtc.OperationError)
    assert isinstance(error, webrtc.RTCException)
    assert error.error_detail == webrtc.RTCErrorDetailType.sctp_failure
    assert error.sctp_cause_code == 12
    assert error.sdp_line_number is None
    with pytest.raises(ValueError, match='not a valid RTCErrorDetailType'):
        webrtc.RTCErrorInit(mistyped('nonsense'))


def test_rtc_error_init_from_json() -> None:
    """The init can come from its JSON form, with camelCase names and unknown ones ignored."""
    init = webrtc.RTCErrorInit.from_json({'errorDetail': 'sdp-syntax-error', 'sdpLineNumber': 3, 'unknown': 1})
    error = webrtc.RTCError(init, 'bad')

    assert error.error_detail == webrtc.RTCErrorDetailType.sdp_syntax_error
    assert error.sdp_line_number == 3
    assert str(error) == 'bad'
    with pytest.raises(TypeError, match='error_detail'):
        webrtc.RTCErrorInit.from_json({})
