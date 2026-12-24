#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import dataclasses
import faulthandler
import functools
import gc
import inspect
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Callable, Protocol, TypeVar, cast

import pytest
from typing_extensions import Never, override

import webrtc
import wrtc
from tests.timing import seconds
from webrtc.utils import loops

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Generator

#: The fixture creating connections with a configuration
CreatePC = Callable[..., webrtc.RTCPeerConnection]

_T = TypeVar('_T')


def stats_of_type(report: webrtc.RTCStatsReport, stats_type: str) -> list[webrtc.RTCStats]:
    """The stats of a type in a report."""
    return [stats for stats in report.values() if stats.type == stats_type]


async def available_outgoing_bitrate(pc: webrtc.RTCPeerConnection) -> float | None:
    """The bandwidth estimate of the selected candidate pair, the only one that has it."""
    report = await pc.get_stats()
    for transport in stats_of_type(report, 'transport'):
        assert isinstance(transport, webrtc.RTCTransportStats)
        if transport.selected_candidate_pair_id is None:
            continue
        pair = report[transport.selected_candidate_pair_id]
        assert isinstance(pair, webrtc.RTCIceCandidatePairStats)
        return pair.available_outgoing_bitrate
    return None


def copy_frame(
    frame: webrtc.RTCEncodedVideoFrame | webrtc.RTCEncodedAudioFrame,
) -> webrtc.RTCEncodedVideoFrame | webrtc.RTCEncodedAudioFrame:
    """A copy of an encoded frame, by the constructor of its kind."""
    if isinstance(frame, webrtc.RTCEncodedVideoFrame):
        return webrtc.RTCEncodedVideoFrame(frame)
    return webrtc.RTCEncodedAudioFrame(frame)


def mistyped(value: object) -> _T:
    """A value of the wrong type, passed where a test checks that the library rejects it at runtime."""
    return cast('_T', value)


async def exchange_offer(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    offer = await caller.create_offer()
    await caller.set_local_description(offer)
    await callee.set_remote_description(offer)


async def exchange_answer(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    answer = await callee.create_answer()
    await callee.set_local_description(answer)
    await caller.set_remote_description(answer)


async def exchange_offer_answer(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
    await exchange_offer(caller, callee)
    await exchange_answer(caller, callee)


async def generate_answer(offer: webrtc.RTCSessionDescriptionInit) -> webrtc.RTCSessionDescriptionInit:
    pc = webrtc.RTCPeerConnection()

    await pc.set_remote_description(offer)
    answer = await pc.create_answer()

    pc.close()

    return answer


#: How long helpers wait by default, stretched on slow builds
WAIT = seconds(10)

#: How long a test waits to see that something doesn't happen
QUIET_PERIOD = 0.3


async def called(function: Callable[[], _T | Awaitable[_T]]) -> _T:
    """Calls the function, awaiting an awaitable result."""
    result = function()
    return await result if inspect.isawaitable(result) else result


async def wait_until(predicate: Callable[[], object], what: str, timeout: float = WAIT) -> None:
    """Polls until the predicate (a function or a coroutine function) is true.

    Raises:
        TimeoutError: The predicate isn't true in time, the message names what it waited for.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not bool(await called(predicate)):
        if loop.time() > deadline:
            msg = f'Timed out waiting for {what}'
            raise TimeoutError(msg)
        await asyncio.sleep(0.05)


async def wait_progressing(
    progress: Callable[[], float | Awaitable[float]],
    done: Callable[[], object],
    what: str,
    *,
    stall: float = 10,
) -> None:
    """Polls until ``done()`` while ``progress()`` (a function or a coroutine function) grows.

    A slow run goes on, one stuck ``stall`` seconds fails.

    Raises:
        TimeoutError: Nothing progressed for ``stall`` seconds; the message names what it waited for.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + stall
    last = await called(progress)
    while not bool(done()):
        # read before the deadline: one poll may outlast it on a busy loop
        current = await called(progress)
        if current > last:
            deadline = loop.time() + stall
            last = current
        if loop.time() > deadline:
            msg = f'Timed out waiting for {what}: no progress for {stall} s, at {last}'
            raise TimeoutError(msg)
        await asyncio.sleep(0.05)


async def delivered() -> None:
    """Returns once the events libwebrtc's threads queued so far were delivered on this loop, handlers called.

    A deterministic stand-in for sleeping until nothing more happens: queued events go before it.
    """
    wrtc._testing.flush()
    loop = asyncio.get_running_loop()
    done: asyncio.Future[None] = loop.create_future()
    loops.LoopState.of(loop).post(lambda: done.set_result(None))
    await done
    # handlers scheduled by those events run in the iteration after
    await next_task()


def report_first_exception(reported: asyncio.Future[dict[str, object]]) -> None:
    """Sets the running loop's exception handler to set the future to the first context it gets."""

    def handle(_loop: asyncio.AbstractEventLoop, context: dict[str, object]) -> None:
        if not reported.done():
            reported.set_result(context)

    asyncio.get_running_loop().set_exception_handler(handle)


async def wait_for_ice_gathering_complete(pc: webrtc.RTCPeerConnection, timeout: float = WAIT) -> None:
    await wait_until(lambda: pc.ice_gathering_state == webrtc.RTCIceGatheringState.complete, 'ICE gathering', timeout)


class NamedEvents(Protocol):
    """An event target with untyped names."""

    def on(self, name: str, handler: Callable[[webrtc.Event], object], /) -> object: ...

    def off(self, name: str, handler: Callable[[webrtc.Event], object], /) -> None: ...


def wait_for_event(
    target: webrtc.EventTarget[Never],
    name: str,
    timeout: float = WAIT,
    *,
    predicate: Callable[[webrtc.Event], bool] | None = None,
) -> Awaitable[webrtc.Event]:
    """Registers for the next event of a type (the next one the predicate accepts, if given) right away.

    Returns:
        An awaitable of the event.
    """
    future = asyncio.get_running_loop().create_future()
    events = cast('NamedEvents', target)

    def on_event(event: webrtc.Event) -> None:
        if not future.done() and (predicate is None or predicate(event)):
            events.off(name, on_event)
            future.set_result(event)

    _ = events.on(name, on_event)
    return asyncio.wait_for(future, timeout)


async def next_task() -> None:
    """Lets the current task end, like awaiting a timer.

    What a task keeps until it ends (like the parameters of a sender) expires, and callbacks posted meanwhile run.
    asyncio.sleep(0) doesn't end it: the code it resumes is like a microtask of the same task.
    """
    loop = asyncio.get_running_loop()
    timer = loop.create_future()
    loop.call_later(0, timer.set_result, None)
    await timer


async def asleep() -> None:
    """Delivers what is queued until no drain is scheduled, so that under :func:`undelivered` later records wait.

    A drain woken before the Dispatcher parked takes the records posted after, as a mailbox stays awake until a take
    finds it empty.
    """
    state = loops.LoopState.of(asyncio.get_running_loop())
    await delivered()
    # a drain that ended with records left schedules the next one itself
    while state.drain_scheduled:
        await delivered()


@contextlib.contextmanager
def undelivered() -> Generator[None, None, None]:
    """Keeps what libwebrtc's threads post in the mailboxes, by parking the Dispatcher's wake.

    Only loops woken through the Dispatcher wait (``LoopState.watches_pipe = False`` before their first drain).
    Timers still run on them.
    """
    wrtc._testing.park('dispatcher.wake')
    try:
        # a post into an empty mailbox wakes the Dispatcher, which parks: later wakes queue behind it
        wrtc._testing.post(wrtc.Mailbox(), 'event', 1)
        assert wrtc._testing.parked('dispatcher.wake', seconds(5))
        yield
    finally:
        wrtc._testing.release('dispatcher.wake')


def exit_code_within(pid: int, timeout: float) -> int | None:
    """A forked child's exit code, or None if killed on timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done != 0:
            return os.waitstatus_to_exitcode(status)
        time.sleep(0.05)
    os.kill(pid, 9)
    return None


def start_threads(*targets: Callable[[], object]) -> list[threading.Thread]:
    """Daemon threads running the targets, started."""
    threads = [threading.Thread(target=target, daemon=True) for target in targets]
    for thread in threads:
        thread.start()
    return threads


def register_stack_dump() -> None:
    """Python stacks of all threads on SIGUSR1, for debugging hangs (make stacks, make hunt)."""
    if sys.platform != 'win32':
        # the descriptor: under pytest, sys.stderr is a capture object without one
        faulthandler.register(signal.SIGUSR1, file=2, all_threads=True)


# tasks adding candidates, kept until done (the loop only keeps a weak reference to a task)
_adding_candidates: set[asyncio.Task[None]] = set()


def release_stranded_candidates() -> bool:
    """Drops the tasks adding candidates whose loop closed before they ended, which never run again.

    A candidate that comes as a test's loop closes starts one, and it keeps its connections.

    Returns:
        Whether there were any.
    """
    stranded = {task for task in _adding_candidates if task.get_loop().is_closed()}
    _adding_candidates.difference_update(stranded)
    for task in stranded:
        # one that never started would warn, and pytest keeps the coroutine of a warning, with its connection
        task.get_coro().close()
    return bool(stranded)


async def _add_ice_candidate(pc: webrtc.RTCPeerConnection, candidate: webrtc.RTCIceCandidate) -> None:
    try:
        await pc.add_ice_candidate(candidate)
    except webrtc.InvalidStateError:
        # a test may close the connection before the candidates of the other one are added
        if pc.signaling_state != webrtc.RTCSignalingState.closed:
            raise


def start_adding(pc: webrtc.RTCPeerConnection, candidate: webrtc.RTCIceCandidate) -> None:
    """Adds a candidate in a task."""
    task = asyncio.ensure_future(_add_ice_candidate(pc, candidate))
    _adding_candidates.add(task)
    task.add_done_callback(_adding_candidates.discard)


def _trickle(
    pc: webrtc.RTCPeerConnection,
    other: webrtc.RTCPeerConnection,
    admits: Callable[[webrtc.RTCIceCandidate], bool] | None = None,
) -> None:
    """Adds the candidates of a connection to the other one, holding them until it has a remote description."""
    held: list[webrtc.RTCIceCandidate] = []

    def on_candidate(event: webrtc.RTCPeerConnectionIceEvent) -> None:
        if event.candidate is None:
            return
        if admits is not None and not admits(event.candidate):
            return
        # as signaling would: a candidate before the offer or answer is rejected
        if other.remote_description is None:
            held.append(event.candidate)
        else:
            start_adding(other, event.candidate)

    def on_signaling_state(_event: webrtc.Event) -> None:
        if other.remote_description is not None:
            for candidate in held:
                start_adding(other, candidate)
            held.clear()

    pc.on('icecandidate', on_candidate)
    other.on('signalingstatechange', on_signaling_state)


def exchange_ice_candidates(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    admits: Callable[[webrtc.RTCIceCandidate], bool] | None = None,
) -> None:
    """Trickles the candidates of each connection to the other, filtered by ``admits``."""
    _trickle(caller, callee, admits)
    _trickle(callee, caller, admits)


async def connect(caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection, timeout: float = WAIT) -> None:
    """Negotiates and waits until both connections are connected."""
    exchange_ice_candidates(caller, callee)
    await exchange_offer_answer(caller, callee)

    def connected() -> bool:
        return all(pc.connection_state == webrtc.RTCPeerConnectionState.connected for pc in (caller, callee))

    await wait_until(connected, 'both connections to connect', timeout)


async def wait_until_unmuted(track: webrtc.MediaStreamTrack, timeout: float = WAIT) -> None:
    """Waits until media arrives on a remote track, which may take longer than connecting."""
    if track.muted:
        await wait_for_event(track, 'unmute', timeout)


def capture_mode(track: webrtc.MediaStreamTrack) -> tuple[int | None, int | None, float | None]:
    """The width, height and frame rate a camera track captures at."""
    settings = track.get_settings()
    return settings.width, settings.height, settings.frame_rate


def reader_of(
    track: webrtc.MediaStreamTrack, max_buffer_size: int | None = None
) -> webrtc.ReadableStreamDefaultReader[webrtc.VideoFrame | webrtc.AudioData]:
    """A reader of a new processor of the track."""
    init = webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=max_buffer_size)
    return webrtc.MediaStreamTrackProcessor(init).readable.get_reader()


async def connect_track(
    caller: webrtc.RTCPeerConnection,
    callee: webrtc.RTCPeerConnection,
    track: webrtc.MediaStreamTrack,
    *,
    timeout: float = WAIT,
) -> webrtc.MediaStreamTrack:
    """Sends a track from the caller, connects, and returns the remote track of the callee."""
    caller.add_track(track)
    track_event = wait_for_event(callee, 'track', timeout)
    await connect(caller, callee, timeout)
    event = await track_event
    assert isinstance(event, webrtc.RTCTrackEvent)
    return event.track


async def write_video(
    generator: webrtc.VideoTrackGenerator,
    data: bytes,
    size: tuple[int, int],
    *,
    stop: asyncio.Event,
    interval: float = 1 / 30,
) -> None:
    """Writes I420 frames of the data and the size to a generator, one an interval, until stopped."""
    width, height = size
    init = webrtc.VideoFrameBufferInit(format='I420', coded_width=width, coded_height=height, timestamp=0)
    await write_frames(generator, data, init, stop=stop, interval=interval)


async def write_frames(
    generator: webrtc.VideoTrackGenerator,
    data: bytes,
    init: webrtc.VideoFrameBufferInit,
    *,
    stop: asyncio.Event,
    interval: float = 1 / 30,
) -> None:
    """Writes frames of the data and the init to a generator, one an interval and timed as such, until stopped."""
    writer = generator.writable.get_writer()
    timestamp = 0
    while not stop.is_set():
        await writer.write(webrtc.VideoFrame(data, dataclasses.replace(init, timestamp=timestamp)))
        timestamp += round(interval * 1_000_000)
        await asyncio.sleep(interval)

    writer.release_lock()


@contextlib.asynccontextmanager
async def writing(write: Callable[..., Awaitable[None]], *args: object, **kwargs: object) -> AsyncGenerator[None]:
    """Runs write(*args, stop=stop, **kwargs) in a task for the block, then stops it."""
    stop = asyncio.Event()
    task = asyncio.ensure_future(write(*args, stop=stop, **kwargs))
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(task, seconds(10))


#: seconds for native counts to settle, and the polling interval
SETTLE_TIMEOUT = 2
SETTLE_INTERVAL = 0.05


def collect() -> None:
    """Collects twice: the first pass can free more garbage."""
    gc.collect()
    gc.collect()


def _alive_once_dispatched() -> tuple[dict[str, int], int]:
    """The counts once the Dispatcher is idle."""
    wrtc._testing.dispatcher_idle()
    return wrtc._alive(), wrtc._alive_factories()


def settled_alive(released: Callable[[dict[str, int], int], bool] | None = None) -> tuple[dict[str, int], int]:
    """Native object and factory counts, polled until ``released`` (or two equal readings) or a stall in releases."""
    collect()
    alive, factories = _alive_once_dispatched()
    deadline = time.monotonic() + SETTLE_TIMEOUT
    fewest = sum(alive.values()) + factories
    while not (released is not None and released(alive, factories)) and time.monotonic() < deadline:
        time.sleep(SETTLE_INTERVAL)
        gc.collect()
        current = _alive_once_dispatched()
        # equal readings don't mean released: an in-flight destructor keeps its count flat
        if released is None and current == (alive, factories):
            break

        alive, factories = current
        total = sum(alive.values()) + factories
        # a slow release goes on; a leak stays flat
        if total < fewest:
            deadline = time.monotonic() + SETTLE_TIMEOUT
            fewest = total
    return alive, factories


# the memory of sanitizers (ASan quarantine, TSan shadow) hides leaks from resident memory
SANITIZED: bool = wrtc._sanitized
skip_if_sanitized = pytest.mark.skipif(SANITIZED, reason='resident memory says nothing under sanitizers')


def open_descriptors() -> int:
    """The number of file descriptors the process has open (POSIX only)."""
    return sum(1 for _ in pathlib.Path('/dev/fd').iterdir())


def rss_bytes() -> int:
    """The resident memory of the process, in bytes."""
    if sys.platform.startswith('linux'):
        statm = pathlib.Path('/proc/self/statm').read_text(encoding='utf-8')
        return int(statm.split()[1]) * os.sysconf('SC_PAGE_SIZE')
    if sys.platform == 'win32':

        class Counters(ctypes.Structure):
            """PROCESS_MEMORY_COUNTERS."""

            _fields_ = [
                ('cb', ctypes.c_ulong),
                ('PageFaultCount', ctypes.c_ulong),
                ('PeakWorkingSetSize', ctypes.c_size_t),
                ('WorkingSetSize', ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t),
                ('PeakPagefileUsage', ctypes.c_size_t),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        process = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb)
        return int(counters.WorkingSetSize)
    # macOS and other BSDs
    return int(subprocess.check_output(['/bin/ps', '-o', 'rss=', '-p', str(os.getpid())])) * 1024


#: The root of the project, which has the tests package (pytest may run from elsewhere, like cibuildwheel)
ROOT = pathlib.Path(__file__).resolve().parent.parent


class _RelaySocket(asyncio.DatagramProtocol):
    def __init__(self, relay: UdpRelay) -> None:
        self.relay = relay
        self.transport: asyncio.DatagramTransport | None = None
        self.peer: tuple[str, int] | None = None
        self.other: _RelaySocket | None = None

    @override
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast('asyncio.DatagramTransport', transport)

    @override
    def datagram_received(self, data: bytes, addr: object) -> None:
        if self.peer is None or self.other is None or self.other.transport is None:
            return

        if self.relay.paused:
            return

        self.relay.inspect(data)
        forward = self.other.transport.sendto
        asyncio.get_running_loop().call_later(self.relay.delay, forward, data, self.peer)


class UdpRelay:
    """Relays the packets of two connections through local sockets, which can delay them, or drop them while paused."""

    def __init__(self, delay: float = 0) -> None:
        self.delay = delay
        #: Whether packets are dropped instead of relayed
        self.paused = False
        #: The DTLS handshake messages sent in packets of their own, by type
        self.handshakes: set[int] = set()
        self._sockets: list[_RelaySocket] = []

    async def connect(self, caller: webrtc.RTCPeerConnection, callee: webrtc.RTCPeerConnection) -> None:
        caller_candidates: list[webrtc.RTCIceCandidate] = []
        callee_candidates: list[webrtc.RTCIceCandidate] = []
        caller.on('icecandidate', functools.partial(_collect, caller_candidates))
        callee.on('icecandidate', functools.partial(_collect, callee_candidates))
        await exchange_offer_answer(caller, callee)
        for pc in (caller, callee):
            await wait_until(lambda pc=pc: pc.ice_gathering_state == 'complete', 'ICE gathering')

        for_callee, for_caller = await self.bridge(caller_candidates, callee_candidates)
        await _add_ice_candidate(callee, for_callee)
        await _add_ice_candidate(caller, for_caller)

    async def bridge(
        self, caller_candidates: list[webrtc.RTCIceCandidate], callee_candidates: list[webrtc.RTCIceCandidate]
    ) -> tuple[webrtc.RTCIceCandidate, webrtc.RTCIceCandidate]:
        """Opens the sockets between a candidate of each side: its loopback IPv4 one, or else its first IPv4 one.

        Returns:
            The caller's candidate moved to its socket, for the callee, and the callee's, for the caller.
        """
        caller_candidate = _relayable(caller_candidates)
        callee_candidate = _relayable(callee_candidates)
        for_caller = await self._open_socket(caller_candidate)
        for_callee = await self._open_socket(callee_candidate)
        for_caller.other = for_callee
        for_callee.other = for_caller
        return _moved(caller_candidate, for_caller), _moved(callee_candidate, for_callee)

    async def _open_socket(self, candidate: webrtc.RTCIceCandidate) -> _RelaySocket:
        """A local socket relaying to the candidate."""
        address = cast('str', candidate.address)
        loop = asyncio.get_running_loop()
        _, socket = await loop.create_datagram_endpoint(lambda: _RelaySocket(self), local_addr=(address, 0))
        socket.peer = (address, cast('int', candidate.port))
        self._sockets.append(socket)
        return socket

    async def reopen(self, outage: float) -> None:
        """Closes the sockets and opens them on the same ports later: meanwhile the system refuses the packets."""
        addresses: list[tuple[str, int]] = []
        for socket in self._sockets:
            assert socket.transport is not None
            addresses.append(socket.transport.get_extra_info('sockname'))

        self.paused = True
        # what is on its way through the relay leaves first
        await asyncio.sleep(self.delay + 0.05)
        self.close()
        await asyncio.sleep(outage)

        loop = asyncio.get_running_loop()
        for socket, address in zip(self._sockets, addresses):
            _ = await loop.create_datagram_endpoint(lambda socket=socket: socket, local_addr=address)
        self.paused = False

    def close(self) -> None:
        for socket in self._sockets:
            if socket.transport is not None:
                socket.transport.close()

    def inspect(self, packet: bytes) -> None:
        # a DTLS handshake record in clear (RFC 7983)
        if len(packet) > 13 and packet[0] == 22:
            self.handshakes.add(packet[13])


def _collect(candidates: list[webrtc.RTCIceCandidate], event: webrtc.RTCPeerConnectionIceEvent) -> None:
    if event.candidate is not None:
        candidates.append(event.candidate)


def _is_ipv4_udp_host(candidate: webrtc.RTCIceCandidate) -> bool:
    is_udp_host = (candidate.protocol, candidate.type) == ('udp', 'host')
    return is_udp_host and candidate.address is not None and ':' not in candidate.address


def _relayable(candidates: list[webrtc.RTCIceCandidate]) -> webrtc.RTCIceCandidate:
    """The loopback IPv4 host candidate, or else the first IPv4 one."""
    ipv4 = [candidate for candidate in candidates if _is_ipv4_udp_host(candidate)]
    return next((candidate for candidate in ipv4 if candidate.address == '127.0.0.1'), ipv4[0])


def _moved(candidate: webrtc.RTCIceCandidate, socket: _RelaySocket) -> webrtc.RTCIceCandidate:
    assert socket.transport is not None
    address, port = socket.transport.get_extra_info('sockname')
    # candidate:<foundation> <component> <transport> <priority> <address> <port> ...
    fields = candidate.candidate.split()
    fields[4:6] = [address, str(port)]
    return webrtc.RTCIceCandidate(' '.join(fields), candidate.sdp_mid, candidate.sdp_m_line_index)
