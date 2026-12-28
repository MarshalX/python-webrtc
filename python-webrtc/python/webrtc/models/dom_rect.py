#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The rectangles of the Geometry Interfaces, which say what part of a frame to show or copy."""

from __future__ import annotations

from dataclasses import dataclass

from webrtc.utils.dictionary import Dictionary


@dataclass(frozen=True)
class DOMRectReadOnly:
    """An immutable rectangle, like the coded or visible part of a frame.

    The width and height may be negative. The edges are then measured from ``x`` and ``y`` backwards.

    See :mdn:`DOMRectReadOnly`.

    Args:
        x (:obj:`float`, optional): The horizontal origin, 0 by default.
        y (:obj:`float`, optional): The vertical origin, 0 by default.
        width (:obj:`float`, optional): The width, 0 by default.
        height (:obj:`float`, optional): The height, 0 by default.
    """

    x: float = 0
    y: float = 0
    width: float = 0
    height: float = 0

    @property
    def top(self) -> float:
        """:obj:`float`: The smaller of ``y`` and ``y`` plus ``height``.

        See :mdn:`DOMRectReadOnly/top`.
        """
        return min(self.y, self.y + self.height)

    @property
    def right(self) -> float:
        """:obj:`float`: The larger of ``x`` and ``x`` plus ``width``.

        See :mdn:`DOMRectReadOnly/right`.
        """
        return max(self.x, self.x + self.width)

    @property
    def bottom(self) -> float:
        """:obj:`float`: The larger of ``y`` and ``y`` plus ``height``.

        See :mdn:`DOMRectReadOnly/bottom`.
        """
        return max(self.y, self.y + self.height)

    @property
    def left(self) -> float:
        """:obj:`float`: The smaller of ``x`` and ``x`` plus ``width``.

        See :mdn:`DOMRectReadOnly/left`.
        """
        return min(self.x, self.x + self.width)

    @classmethod
    def from_rect(cls, other: DOMRectInit | DOMRectReadOnly | None = None) -> DOMRectReadOnly:
        """Creates a rectangle with the origin and size of another one.

        See :mdn:`DOMRectReadOnly/fromRect_static`.

        Args:
            other (:obj:`DOMRectInit` or :obj:`DOMRectReadOnly`, optional): The rectangle to copy. When left
                out, the result is an empty rectangle at the origin.

        Returns:
            :obj:`DOMRectReadOnly`: The new rectangle.
        """
        if other is None:
            return cls()
        return cls(other.x, other.y, other.width, other.height)

    def to_json(self) -> dict[str, float]:
        """Serializes the rectangle, including its edges.

        See :mdn:`DOMRectReadOnly/toJSON`.

        Returns:
            :obj:`dict`: The ``x``, ``y``, ``width``, ``height``, ``top``, ``right``, ``bottom`` and ``left`` values.
        """
        return {
            'x': self.x,
            'y': self.y,
            'width': self.width,
            'height': self.height,
            'top': self.top,
            'right': self.right,
            'bottom': self.bottom,
            'left': self.left,
        }

    #: Alias for :meth:`from_rect`
    fromRect = from_rect  # ruff: ignore[implicit-class-var-in-dataclass]
    #: Alias for :meth:`to_json`
    toJSON = to_json  # ruff: ignore[implicit-class-var-in-dataclass]


@dataclass
class DOMRectInit(Dictionary):
    """A rectangle passed as an option, like the visible part of a new frame.

    Wherever one is accepted, a :obj:`DOMRectReadOnly` is accepted too.

    See :mdn:`DOMRectReadOnly/fromRect_static`.

    Args:
        x (:obj:`float`, optional): The horizontal origin, 0 by default.
        y (:obj:`float`, optional): The vertical origin, 0 by default.
        width (:obj:`float`, optional): The width, 0 by default.
        height (:obj:`float`, optional): The height, 0 by default.
    """

    x: float = 0
    y: float = 0
    width: float = 0
    height: float = 0
