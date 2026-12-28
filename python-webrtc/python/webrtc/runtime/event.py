#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The event object that :obj:`webrtc.EventTarget` handlers are called with."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing_extensions import Never

    import webrtc


class Event:
    """An event of a WebRTC object. Events that carry nothing but their name are of this class.

    See :mdn:`Event`.

    Args:
        type (:obj:`str`): The name of the event, like ``'signalingstatechange'``.

    Attributes:
        type (:obj:`str`): The name of the event. See :mdn:`Event/type`.
        target (:obj:`webrtc.EventTarget`, optional): The object that emitted the event, or :obj:`None` until
            it's dispatched. See :mdn:`Event/target`.
    """

    def __init__(self, type: str) -> None:
        self.type = type
        self.target: webrtc.EventTarget[Never] | None = None

    def __repr__(self) -> str:
        fields = ', '.join(f'{name}={value!r}' for name, value in vars(self).items() if name != 'target')
        return f'{type(self).__name__}({fields})'
