#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Immutable bytes with a MIME type.

A data channel delivers binary messages as blobs when its binary type is ``'blob'``.
"""

from __future__ import annotations

import asyncio
import codecs
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar, Union

from webrtc.enums import EndingType, EndingTypeValue
from webrtc.streams import ReadableStream
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.strings import usv_string

if TYPE_CHECKING:
    import builtins
    from collections.abc import Iterable

    from webrtc.streams import ReadableStreamDefaultController

#: A part of a new :obj:`Blob`. It can be a :obj:`str`, a bytes-like object or another :obj:`Blob`.
BlobPart = Union[str, bytes, bytearray, memoryview, 'Blob']
_T = TypeVar('_T')

_PRINTABLE_ASCII = range(0x20, 0x7F)
_STREAM_CHUNK_SIZE = 65536
_UTF8_WITHOUT_BOM = 'utf-8-sig'
_REPLACE_INVALID_BYTES = 'replace'


def _done(value: _T) -> asyncio.Future[_T]:
    future = asyncio.get_running_loop().create_future()
    future.set_result(value)
    return future


def _content_type(value: str) -> str:
    value = str(value)
    printable = all(ord(char) in _PRINTABLE_ASCII for char in value)
    return value.lower() if printable else ''


def _with_platform_line_endings(text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n').replace('\n', os.linesep)


def _clamped_index(index: int, size: int) -> int:
    counts_from_end = index < 0
    if counts_from_end:
        return max(size + index, 0)
    return min(index, size)


def _decode(data: builtins.bytes) -> str:
    return data.decode(_UTF8_WITHOUT_BOM, _REPLACE_INVALID_BYTES)


@dataclass
class BlobPropertyBag(Dictionary):
    """The options of a new :obj:`Blob`.

    See :mdn:`Blob/Blob`.

    Args:
        type (:obj:`str`, optional): The MIME type. The blob lowercases it, or leaves it empty if it has characters
            outside of U+0020 to U+007E.
        endings (:obj:`webrtc.EndingType`, optional): How the line endings of the :obj:`str` parts are written.
            The default is ``'transparent'``, which keeps them as they are.
    """

    type: str = ''
    endings: EndingType | EndingTypeValue = EndingType.transparent


class _BlobSource:
    def __init__(self, data: builtins.bytes, *, text: bool) -> None:
        self._data = data
        self._offset = 0
        self._decoder = codecs.getincrementaldecoder(_UTF8_WITHOUT_BOM)(_REPLACE_INVALID_BYTES) if text else None

    def pull(self, controller: ReadableStreamDefaultController[bytes | str]) -> None:
        chunk = self._data[self._offset : self._offset + _STREAM_CHUNK_SIZE]
        self._offset += len(chunk)
        final = self._offset >= len(self._data)

        if self._decoder is None:
            if len(chunk) > 0:
                controller.enqueue(chunk)
        else:
            text = self._decoder.decode(chunk, final=final)
            if text != '':
                controller.enqueue(text)
        if final:
            controller.close()


class Blob:
    """Immutable bytes with a MIME type.

    The bytes are held in memory. ``bytes(blob)`` and ``len(blob)`` give the bytes and their number, and blobs with
    the same bytes and type are equal. The reading methods return futures that are already done, so they must be
    called while an event loop runs.

    See :mdn:`Blob`.

    Args:
        blob_parts (iterable of :obj:`BlobPart`, optional): The parts, concatenated. A :obj:`str` is encoded as UTF-8,
            with lone surrogates replaced by U+FFFD.
        options (:obj:`BlobPropertyBag`, optional): The MIME type, and how the line endings of strings are written.
    """

    def __init__(self, blob_parts: Iterable[BlobPart] | None = None, options: BlobPropertyBag | None = None) -> None:
        if blob_parts is None:
            blob_parts = ()
        if options is None:
            options = BlobPropertyBag()

        native = EndingType(options.endings) == EndingType.native
        chunks: list[builtins.bytes] = []
        for part in blob_parts:
            if isinstance(part, Blob):
                chunks.append(part._bytes)
            elif isinstance(part, str):
                text = usv_string(part)
                if native:
                    text = _with_platform_line_endings(text)
                chunks.append(text.encode())
            else:
                chunks.append(bytes(memoryview(part)))
        self._bytes = b''.join(chunks)
        self._type = _content_type(options.type)

    @property
    def size(self) -> int:
        """:obj:`int`: The number of bytes.

        See :mdn:`Blob/size`.
        """
        return len(self._bytes)

    @property
    def type(self) -> str:
        """:obj:`str`: The MIME type in lowercase, empty if unknown.

        See :mdn:`Blob/type`.
        """
        return self._type

    def slice(self, start: int = 0, end: int | None = None, content_type: str = '') -> Blob:
        """Returns a new blob with a range of the bytes. Indices out of range are clamped.

        See :mdn:`Blob/slice`.

        Args:
            start (:obj:`int`, optional): The index of the first byte, counted from the end if negative.
            end (:obj:`int`, optional): The index after the last byte, counted from the end if negative. The end of
                the blob by default.
            content_type (:obj:`str`, optional): The MIME type of the new blob, empty by default.

        Returns:
            :obj:`Blob`: The new blob.
        """
        size = len(self._bytes)
        start = _clamped_index(start, size)
        end = size if end is None else _clamped_index(end, size)
        part = self._bytes[start : max(start, end)]
        return Blob([part], BlobPropertyBag(type=content_type))

    def array_buffer(self) -> asyncio.Future[bytes]:
        """Reads the bytes. They come as :obj:`bytes`, where the specification gives an array buffer.

        See :mdn:`Blob/arrayBuffer`.

        Returns:
            :obj:`asyncio.Future` of :obj:`bytes`: The bytes, already done.
        """
        return _done(self._bytes)

    def bytes(self) -> asyncio.Future[bytes]:
        """Reads the bytes. They come as :obj:`bytes`, where the specification gives a byte array.

        See :mdn:`Blob/bytes`.

        Returns:
            :obj:`asyncio.Future` of :obj:`bytes`: The bytes, already done.
        """
        return _done(self._bytes)

    def text(self) -> asyncio.Future[str]:
        """Reads the bytes decoded as UTF-8. A leading BOM is dropped, and invalid bytes become U+FFFD.

        See :mdn:`Blob/text`.

        Returns:
            :obj:`asyncio.Future` of :obj:`str`: The text, already done.
        """
        return _done(_decode(self._bytes))

    def stream(self) -> ReadableStream[builtins.bytes]:
        """Returns a stream of the bytes, in :obj:`bytes` chunks of up to 64 KiB.

        See :mdn:`Blob/stream`.

        Returns:
            :obj:`webrtc.ReadableStream` of :obj:`bytes`: The stream.
        """
        return ReadableStream(_BlobSource(self._bytes, text=False))

    def text_stream(self) -> ReadableStream[str]:
        """Returns a stream of :obj:`str` chunks, decoded from the bytes the same way :meth:`text` does.

        See :mdn:`Blob/textStream`.

        Returns:
            :obj:`webrtc.ReadableStream` of :obj:`str`: The stream.
        """
        return ReadableStream(_BlobSource(self._bytes, text=True))

    def __bytes__(self) -> builtins.bytes:
        return self._bytes

    def __len__(self) -> int:
        return len(self._bytes)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Blob):
            return self._bytes == other._bytes and self._type == other._type
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self._bytes, self._type))

    def __repr__(self) -> str:
        return f'<webrtc.Blob size={self.size} type={self._type!r}>'

    #: Alias for :meth:`array_buffer`
    arrayBuffer = array_buffer
    #: Alias for :meth:`text_stream`
    textStream = text_stream
