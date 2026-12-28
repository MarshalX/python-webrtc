#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""How a stream measures its queue."""

from __future__ import annotations

import collections
import math
from dataclasses import dataclass
from typing import Callable, ClassVar, Generic, Protocol

from typing_extensions import TypeVar

from webrtc.exceptions import InvalidRangeError
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias

_T = TypeVar('_T', default=object)


@dataclass
class QueuingStrategy(Dictionary, Generic[_T]):
    """How a stream measures its queue, given to the constructor of a stream.

    Args:
        high_water_mark (:obj:`float`, optional): The total size of queued chunks at which the stream signals
            backpressure. :obj:`None` takes the default of the stream.
        size (:obj:`callable`, optional): Returns the size of a chunk. Each chunk counts as 1 if :obj:`None`.
    """

    high_water_mark: float | None = None
    size: Callable[[_T], float] | None = None

    #: Alias for :attr:`high_water_mark`
    highWaterMark: ClassVar[Alias[float | None]] = alias('high_water_mark')


@dataclass(frozen=True)
class _Strategy(Generic[_T]):
    high_water_mark: float
    size: Callable[[_T], float] | None

    def size_of(self, chunk: _T) -> float:
        if self.size is None:
            return 1

        size = float(self.size(chunk))
        if not math.isfinite(size) or size < 0:
            msg = 'The size of a chunk is negative, NaN or infinite'
            raise InvalidRangeError(msg)
        return size


def resolve_strategy(strategy: QueuingStrategy[_T] | None, default_high_water_mark: float) -> _Strategy[_T]:
    """The strategy with its default high water mark, which must be a non-negative number."""
    if strategy is None:
        return _Strategy(default_high_water_mark, None)
    if strategy.high_water_mark is None:
        return _Strategy(default_high_water_mark, strategy.size)

    high_water_mark = float(strategy.high_water_mark)
    if math.isnan(high_water_mark) or high_water_mark < 0:
        msg = 'The high water mark is negative or NaN'
        raise InvalidRangeError(msg)
    return _Strategy(high_water_mark, strategy.size)


def complete_strategy(strategy: QueuingStrategy[_T] | None, default_high_water_mark: float) -> QueuingStrategy[_T]:
    """The same as :func:`resolve_strategy`, as a strategy to give to the constructor of another stream."""
    resolved = resolve_strategy(strategy, default_high_water_mark)
    return QueuingStrategy(resolved.high_water_mark, resolved.size)


class HasSize(Protocol):
    """An entry of a queue."""

    @property
    def size(self) -> float:
        """How much of the queue the entry takes."""
        ...


_Entry = TypeVar('_Entry', bound=HasSize)


class QueueWithSizes(Generic[_Entry]):
    """The queue of a controller, and the total size of its entries."""

    __slots__ = ('entries', 'total_size')

    def __init__(self) -> None:
        self.entries: collections.deque[_Entry] = collections.deque()
        self.total_size = 0.0

    def enqueue(self, entry: _Entry) -> None:
        """Adds an entry to the end."""
        self.entries.append(entry)
        self.total_size += entry.size

    def dequeue(self) -> _Entry:
        """Removes the first entry."""
        entry = self.entries.popleft()
        # spec: rounding errors of the sizes may leave the total below 0
        self.total_size = max(0.0, self.total_size - entry.size)
        return entry

    def reset(self) -> None:
        """Removes every entry."""
        self.entries.clear()
        self.total_size = 0.0
