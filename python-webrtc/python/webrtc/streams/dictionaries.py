#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The options that the methods of streams take, and the result of a read."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Generic, cast

from typing_extensions import TypeVar

from webrtc.enums import ReadableStreamReaderMode, ReadableStreamReaderModeValue
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias

if TYPE_CHECKING:
    import webrtc


_T = TypeVar('_T', default=object)
_O = TypeVar('_O', default=object)


@dataclass
class ReadableStreamGetReaderOptions(Dictionary):
    """The options of :meth:`ReadableStream.get_reader`.

    See :mdn:`ReadableStream/getReader`.

    Args:
        mode (:obj:`webrtc.ReadableStreamReaderMode`, optional): The kind of reader. :obj:`None` gives a default
            reader. ``'byob'`` is refused because there are no byte streams.

    Raises:
        ValueError: If the mode isn't a member of :obj:`webrtc.ReadableStreamReaderMode`.
    """

    mode: ReadableStreamReaderMode | ReadableStreamReaderModeValue | None = None

    def __post_init__(self) -> None:
        if self.mode is not None:
            self.mode = ReadableStreamReaderMode(self.mode)


@dataclass
class ReadableStreamIteratorOptions(Dictionary):
    """The options of :meth:`ReadableStream.values`.

    Args:
        prevent_cancel (:obj:`bool`, optional): Keep the stream open when the iteration stops before the end.
    """

    prevent_cancel: bool = False

    #: Alias for :attr:`prevent_cancel`
    preventCancel: ClassVar[Alias[bool]] = alias('prevent_cancel')


@dataclass
class ReadableWritablePair(Dictionary, Generic[_T, _O]):
    """A writable stream and the readable stream its output comes out of, for :meth:`ReadableStream.pipe_through`.

    See :mdn:`ReadableStream/pipeThrough`.

    Args:
        readable (:obj:`ReadableStream`): The output side.
        writable (:obj:`WritableStream`): The input side.
    """

    readable: webrtc.ReadableStream[_O]
    writable: webrtc.WritableStream[_T]


@dataclass
class StreamPipeOptions(Dictionary):
    """The options of :meth:`ReadableStream.pipe_to` and :meth:`ReadableStream.pipe_through`.

    There's no ``signal``. To stop a pipe, cancel the future that :meth:`ReadableStream.pipe_to` returns.

    See :mdn:`ReadableStream/pipeTo`.

    Args:
        prevent_close (:obj:`bool`, optional): Don't close the destination when the source closes.
        prevent_abort (:obj:`bool`, optional): Don't abort the destination when the source errors or the
            pipe is canceled.
        prevent_cancel (:obj:`bool`, optional): Don't cancel the source when the destination errors or
            the pipe is canceled.
    """

    prevent_close: bool = False
    prevent_abort: bool = False
    prevent_cancel: bool = False

    #: Alias for :attr:`prevent_close`
    preventClose: ClassVar[Alias[bool]] = alias('prevent_close')
    #: Alias for :attr:`prevent_abort`
    preventAbort: ClassVar[Alias[bool]] = alias('prevent_abort')
    #: Alias for :attr:`prevent_cancel`
    preventCancel: ClassVar[Alias[bool]] = alias('prevent_cancel')


@dataclass
class ReadableStreamReadResult(Dictionary, Generic[_T]):
    """The result of :meth:`ReadableStreamDefaultReader.read`.

    See :mdn:`ReadableStreamDefaultReader/read`.

    Args:
        value (optional): The chunk read. It's :obj:`None` when ``done`` is set.
        done (:obj:`bool`, optional): :obj:`True` once the stream is closed and every chunk was read.
    """

    value: _T | None = None
    done: bool = False


def chunk_of(result: ReadableStreamReadResult[_T]) -> _T:
    """The chunk of a result that isn't done. :obj:`None` is a chunk too."""
    return cast('_T', result.value)
