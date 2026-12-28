#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The subset of WHATWG Streams that media processing uses, with readable, writable and transform streams of objects.

Where the specification returns a promise, these methods return an :obj:`asyncio.Future`. The operation starts when
the method is called, before the future is awaited. Byte streams and BYOB readers aren't implemented. Streams are
created and used from a running asyncio event loop.
"""

from __future__ import annotations

from .dictionaries import (
    ReadableStreamGetReaderOptions,
    ReadableStreamIteratorOptions,
    ReadableStreamReadResult,
    ReadableWritablePair,
    StreamPipeOptions,
)
from .queuing import QueuingStrategy
from .readable import ReadableStream, ReadableStreamDefaultController, ReadableStreamDefaultReader
from .transform import TransformStream, TransformStreamDefaultController
from .writable import WritableStream, WritableStreamDefaultController, WritableStreamDefaultWriter

__all__ = [
    'QueuingStrategy',
    'ReadableStream',
    'ReadableStreamDefaultController',
    'ReadableStreamDefaultReader',
    'ReadableStreamGetReaderOptions',
    'ReadableStreamIteratorOptions',
    'ReadableStreamReadResult',
    'ReadableWritablePair',
    'StreamPipeOptions',
    'TransformStream',
    'TransformStreamDefaultController',
    'WritableStream',
    'WritableStreamDefaultController',
    'WritableStreamDefaultWriter',
]
