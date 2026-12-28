#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Media closed by another thread in the middle of a call: the call works on what it has read, or finds it closed."""

from __future__ import annotations

import itertools
import sys
import threading
from typing import TYPE_CHECKING

import pytest

import webrtc
from tests.helpers.typed import mistyped
from tests.video_frame.small_frames import I420_DATA, i420_4x2
from webrtc.models import rtc_encoded_frame

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType

    import wrtc

    EncodedFrameClass = type[webrtc.RTCEncodedAudioFrame | webrtc.RTCEncodedVideoFrame]
    TraceFunction = Callable[[FrameType, str, object], 'TraceFunction | None']
    EncodedFrame = webrtc.RTCEncodedAudioFrame | webrtc.RTCEncodedVideoFrame

SAMPLES = b'\1\0\2\0'
TIMEOUT = 30

pytestmark = pytest.mark.usefixtures('instruction_events_on_python_3_12')


@pytest.fixture(scope='module')
def instruction_events_on_python_3_12() -> None:
    sys._getframe().f_trace_opcodes = True


def _attribute_cleared_after_each_read(name: str) -> property:
    def read(owner: object) -> object:
        value: object = vars(owner).get(name)
        vars(owner)[name] = None
        return value

    def write(owner: object, value: object) -> None:
        vars(owner)[name] = value

    return property(read, write)


def _copied_pixels(frame: webrtc.VideoFrame) -> bytes:
    pixels = bytearray(len(I420_DATA))
    _ = frame._copy_to(pixels, None)
    return bytes(pixels)


def _copied_samples(audio: webrtc.AudioData) -> bytes:
    samples = bytearray(len(SAMPLES))
    audio.copy_to(samples, webrtc.AudioDataCopyToOptions(plane_index=0))
    return bytes(samples)


def _pixels_of_clone(frame: webrtc.VideoFrame) -> bytes:
    return _copied_pixels(frame.clone())


def _pixels_of_frame_made_from(frame: webrtc.VideoFrame) -> bytes:
    return _copied_pixels(webrtc.VideoFrame(frame))


def _pixels_taken_from(frame: webrtc.VideoFrame) -> bytes:
    return _copied_pixels(webrtc.VideoFrame._from_native((frame._take_resource(), 0, 0, 0)))


def _samples_of_clone(audio: webrtc.AudioData) -> bytes:
    return _copied_samples(audio.clone())


def _samples_taken_from(audio: webrtc.AudioData) -> bytes:
    return _copied_samples(audio._take())


@pytest.fixture
def closing_frame(monkeypatch: pytest.MonkeyPatch) -> webrtc.VideoFrame:
    resource = _attribute_cleared_after_each_read('_resource')
    monkeypatch.setattr(webrtc.VideoFrame, '_resource', resource, raising=False)
    return i420_4x2()


@pytest.mark.parametrize(
    ('attribute', 'expected'),
    [('coded_width', 4), ('coded_height', 2), ('coded_rect', webrtc.DOMRectReadOnly(0, 0, 4, 2))],
)
def test_a_closing_frame_still_reads_its_attributes(
    closing_frame: webrtc.VideoFrame, attribute: str, expected: object
) -> None:
    assert getattr(closing_frame, attribute) == expected


def test_a_closing_frame_still_has_its_repr(closing_frame: webrtc.VideoFrame) -> None:
    assert repr(closing_frame) == '<webrtc.VideoFrame I420 4x2 timestamp=0>'


@pytest.mark.parametrize(
    'pixels_of', [_copied_pixels, _pixels_of_clone, _pixels_of_frame_made_from, _pixels_taken_from]
)
def test_a_closing_frame_still_gives_its_pixels(
    closing_frame: webrtc.VideoFrame, pixels_of: Callable[[webrtc.VideoFrame], bytes]
) -> None:
    assert pixels_of(closing_frame) == I420_DATA


@pytest.mark.parametrize('samples_of', [_copied_samples, _samples_of_clone, _samples_taken_from])
def test_closing_audio_still_gives_its_samples(
    monkeypatch: pytest.MonkeyPatch, samples_of: Callable[[webrtc.AudioData], bytes]
) -> None:
    init = webrtc.AudioDataInit(
        format='s16', sample_rate=48000, number_of_frames=2, number_of_channels=1, timestamp=0, data=SAMPLES
    )
    monkeypatch.setattr(webrtc.AudioData, '_data', _attribute_cleared_after_each_read('_data'), raising=False)

    assert samples_of(webrtc.AudioData(init)) == SAMPLES


class _NativeFrame:
    def __init__(self) -> None:
        self.getMetadata = dict
        self.is_taken = False

    def getData(self) -> bytearray:  # ruff: ignore[invalid-function-name] the name of the native method
        return bytearray() if self.is_taken else bytearray(b'payload')


class _NativeTransformer:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def write(self, native: _NativeFrame, data: bytearray | None) -> bool:
        self.sent.append(bytes(native.getData() if data is None else data))
        native.is_taken = True
        return True


def _encoded_frame(cls: EncodedFrameClass) -> EncodedFrame:
    native: wrtc.RTCEncodedFrame = mistyped(_NativeFrame())
    return cls._from_native(native)


def _write(frame: EncodedFrame) -> bytes:
    transformer = _NativeTransformer()
    native_transformer: wrtc.RTCRtpScriptTransform = mistyped(transformer)
    frame._write_to(native_transformer)
    (sent,) = transformer.sent
    return sent


def _copies(cls: EncodedFrameClass, frame: EncodedFrame) -> list[bytes]:
    try:
        return [bytes(cls(mistyped(frame)).data)]
    except webrtc.DataCloneError:
        return []


def _interrupted_before(
    instruction: int, call: Callable[[], object], action_of_another_thread: Callable[[], object]
) -> bool:
    instructions = itertools.count()
    interrupted = False

    def trace(executing: FrameType, event: str, _arg: object) -> TraceFunction | None:
        nonlocal interrupted
        if executing.f_code.co_filename != rtc_encoded_frame.__file__:
            return None
        executing.f_trace_opcodes = True
        if event == 'opcode' and next(instructions) == instruction:
            interrupted = True
            _ = action_of_another_thread()
        return trace

    previous_trace = sys.gettrace()
    sys.settrace(trace)
    try:
        _ = call()
    finally:
        sys.settrace(previous_trace)
    return interrupted


def _at_each_instruction(scenario: Callable[[int], bool]) -> None:
    interrupted = sum(1 for _ in itertools.takewhile(scenario, itertools.count()))
    assert interrupted > 0


def _with_unread_data(_frame: EncodedFrame) -> bytes:
    return b'payload'


def _with_data_changed_in_place(frame: EncodedFrame) -> bytes:
    frame.data.extend(b' changed in place')
    return b'payload changed in place'


def _with_assigned_data(frame: EncodedFrame) -> bytes:
    frame.data = b'assigned before'
    return b'assigned before'


encoded_frame_classes = pytest.mark.parametrize('cls', [webrtc.RTCEncodedAudioFrame, webrtc.RTCEncodedVideoFrame])
ways_to_prepare_data = pytest.mark.parametrize(
    'prepare_data', [_with_unread_data, _with_data_changed_in_place, _with_assigned_data]
)
either_call_interrupted = pytest.mark.parametrize('interrupted_call', ['write', 'other'])


@encoded_frame_classes
@ways_to_prepare_data
@either_call_interrupted
def test_encoded_frame_read_during_its_write(
    cls: EncodedFrameClass, prepare_data: Callable[[EncodedFrame], bytes], interrupted_call: str
) -> None:
    def scenario(instruction: int) -> bool:
        frame = _encoded_frame(cls)
        data = prepare_data(frame)
        sent: list[bytes] = []
        read: list[bytes] = []

        def write() -> None:
            sent.append(_write(frame))

        def read_data() -> None:
            read.append(bytes(frame.data))

        call, action_of_another_thread = (write, read_data) if interrupted_call == 'write' else (read_data, write)
        interrupted = _interrupted_before(instruction, call, action_of_another_thread)

        assert sent == [data] or not interrupted
        assert read in ([data], [b'']) or not interrupted
        assert frame.data == b'' or not interrupted
        return interrupted

    _at_each_instruction(scenario)


@encoded_frame_classes
@ways_to_prepare_data
@either_call_interrupted
def test_encoded_frame_copied_during_its_write(
    cls: EncodedFrameClass, prepare_data: Callable[[EncodedFrame], bytes], interrupted_call: str
) -> None:
    def scenario(instruction: int) -> bool:
        frame = _encoded_frame(cls)
        data = prepare_data(frame)
        sent: list[bytes] = []
        copied: list[bytes] = []

        def write() -> None:
            sent.append(_write(frame))

        def copy() -> None:
            copied.extend(_copies(cls, frame))

        call, action_of_another_thread = (write, copy) if interrupted_call == 'write' else (copy, write)
        interrupted = _interrupted_before(instruction, call, action_of_another_thread)

        assert sent == [data] or not interrupted
        assert copied in ([], [data])
        assert frame.data == b'' or not interrupted
        return interrupted

    _at_each_instruction(scenario)


@encoded_frame_classes
@ways_to_prepare_data
@either_call_interrupted
def test_data_assigned_during_a_write_is_sent_or_kept(
    cls: EncodedFrameClass, prepare_data: Callable[[EncodedFrame], bytes], interrupted_call: str
) -> None:
    def scenario(instruction: int) -> bool:
        frame = _encoded_frame(cls)
        data = prepare_data(frame)
        sent: list[bytes] = []

        def write() -> None:
            sent.append(_write(frame))

        def assign() -> None:
            frame.data = b'assigned'

        call, action_of_another_thread = (write, assign) if interrupted_call == 'write' else (assign, write)
        interrupted = _interrupted_before(instruction, call, action_of_another_thread)

        is_sent = sent == [b'assigned'] and frame.data == b''
        is_kept = sent == [data] and frame.data == b'assigned'
        assert is_sent or is_kept or not interrupted
        return interrupted

    _at_each_instruction(scenario)


@encoded_frame_classes
def test_data_changed_in_place_is_sent_when_a_slow_read_ends_during_the_write(cls: EncodedFrameClass) -> None:
    def read_is_paused_before(instruction: int) -> bool:
        def scenario(instruction_of_the_write: int) -> bool:
            frame = _encoded_frame(cls)
            read_paused = threading.Event()
            read_resumed = threading.Event()
            pauses: list[bool] = []

            def pause() -> None:
                read_paused.set()
                assert read_resumed.wait(TIMEOUT)

            def read_with_a_pause() -> None:
                pauses.append(_interrupted_before(instruction, lambda: frame.data, pause))
                read_paused.set()

            def finish_read() -> None:
                read_resumed.set()
                reader.join(TIMEOUT)

            sent: list[bytes] = []

            def change_and_write() -> None:
                _ = _with_data_changed_in_place(frame)
                sent.append(_write(frame))

            reader = threading.Thread(target=read_with_a_pause)
            reader.start()
            assert read_paused.wait(TIMEOUT)
            interrupted = _interrupted_before(instruction_of_the_write, change_and_write, finish_read)
            finish_read()

            read_was_paused.append(pauses == [True])
            assert sent == [b'payload changed in place']
            assert frame.data == b''
            return interrupted

        read_was_paused: list[bool] = []
        _at_each_instruction(scenario)
        return all(read_was_paused)

    _at_each_instruction(read_is_paused_before)


@encoded_frame_classes
def test_data_assigned_to_a_written_frame_during_a_read_is_kept(cls: EncodedFrameClass) -> None:
    def scenario(instruction: int) -> bool:
        frame = _encoded_frame(cls)

        def write_then_assign() -> None:
            _ = _write(frame)
            frame.data = b'assigned'

        interrupted = _interrupted_before(instruction, lambda: frame.data, write_then_assign)

        assert frame.data == b'assigned' or not interrupted
        return interrupted

    _at_each_instruction(scenario)


@encoded_frame_classes
def test_concurrent_first_reads_of_data_give_one_object(cls: EncodedFrameClass) -> None:
    def scenario(instruction: int) -> bool:
        frame = _encoded_frame(cls)
        read: list[bytearray] = []

        def read_data() -> None:
            read.append(frame.data)

        interrupted = _interrupted_before(instruction, read_data, read_data)

        assert all(data is frame.data for data in read)
        return interrupted

    _at_each_instruction(scenario)
