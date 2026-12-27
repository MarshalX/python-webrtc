#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Video and audio: what receiving, sending and a call between two processes of a library cost.

Pion is the neutral peer: it sends pre-encoded files unchanged (IVF VP8, Annex B H.264, Ogg Opus) to a measured
receiver, and only counts the RTP of a measured sender (asking for the bitrate cap with REMB). The CPU is of the
measured processes alone, over a window after a warmup.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, Literal, NamedTuple, TypedDict, TypeVar

from benchmarks import fixtures, markdown
from benchmarks.figures import Detail, Figure
from benchmarks.fixtures import Video
from benchmarks.markdown import BASELINE
from benchmarks.runner import MEDIA_LIBRARIES, DriverError, pair
from benchmarks.signaling import Connection
from benchmarks.stats import median

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Sequence
    from typing import IO

    from benchmarks.protocol import Hello, MediaStats
    from benchmarks.runner import Driver, Options, Usage, VideoSource

NO_VIDEO = Video(0, 0, 0, 0)
BATCH = 10
NEUTRAL = 'pion'
OPUS_PACKETS_PER_SECOND = 50
CODECS_MEASURED: dict[str, dict[str, tuple[str, ...]]] = {
    'video_receive': {'wrtc': ('VP8', 'H264', 'H264-High'), 'aiortc': ('VP8', 'H264')},
    'video_send': {'wrtc': ('VP8', 'H264'), 'aiortc': ('VP8', 'H264')},
    'video_call': {'wrtc': ('VP8', 'VP9', 'AV1', 'H264'), 'aiortc': ('VP8', 'H264')},
}
CODECS_PION_SENDS = sorted({codec for codecs in CODECS_MEASURED['video_receive'].values() for codec in codecs})
CEILINGS_OF_AIORTC_ENCODERS = {'VP8': 1_500_000, 'H264': 3_000_000}


@dataclass(frozen=True)
class Plan:
    """The sizes and durations of a run."""

    videos: tuple[Video, ...]
    call_videos: tuple[Video, ...]
    streams: tuple[int, ...]
    warmup: float
    ramp_up: float
    measured: float


QUICK = Plan(
    videos=(Video(1280, 720, 30, 2_500_000),),
    call_videos=(Video(1280, 720, 30, 2_500_000),),
    streams=(1, 10),
    warmup=2,
    ramp_up=3,
    measured=3,
)
FULL = Plan(
    videos=(
        Video(1280, 720, 30, 2_500_000),
        Video(1920, 1080, 30, 5_000_000),
        Video(1920, 1080, 60, 8_000_000),
        Video(3840, 2160, 30, 20_000_000),
    ),
    call_videos=(Video(1280, 720, 30, 2_500_000), Video(1920, 1080, 30, 5_000_000)),
    streams=(1, 10, 50),
    warmup=2,
    ramp_up=10,
    measured=10,
)


class VideoRun(TypedDict):
    """A video case of one pair of processes; the latencies are from writing a frame to reading it on the other side."""

    fps: float
    kbps: float | None
    cpu_ms_per_frame: float
    implementation: str
    latencies_ms: list[float]
    sender_cpu_ms_per_frame: float | None


class AudioRun(TypedDict):
    """An audio case of one pair of processes."""

    cpu_percent_per_stream: float
    delivered: float
    lag_p95_ms: float | None


Run = TypeVar('Run', VideoRun, AudioRun)


class Results(TypedDict):
    """The runs of a measured library by kind, then case (None for a run that failed)."""

    video: dict[str, dict[str, list[VideoRun | None]]]
    audio: dict[str, dict[str, list[AudioRun | None]]]


class MediaResults(TypedDict):
    """The runs by measured library, ffmpeg's one-thread decode time a frame of each file Pion sends, the cases."""

    libraries: dict[str, Results]
    reference_ms: dict[str, float]
    order: list[str]


@dataclass(frozen=True)
class Case:
    """A run to make: a kind, a measured library, and a codec and a video, or a count of audio streams."""

    kind: str
    library: str
    codec: str = ''
    video: Video = NO_VIDEO
    streams: int = 0

    @property
    def name(self) -> str:
        """Like ``VP8 720p30 2.5 Mbps`` or ``10 streams``."""
        if self.streams == 0:
            return f'{self.codec} {self.video.name}'
        return f'{self.streams} stream' if self.streams == 1 else f'{self.streams} streams'

    @property
    def label(self) -> str:
        """Like ``video_send VP8 720p30 1.5 Mbps``: what ``--case`` matches."""
        return f'{self.kind} {self.name}'

    def source(self, path: str, *, numbered: bool = False) -> VideoSource:
        """The arguments of ``video_send`` for the case's video."""
        video = self.video
        return {
            'path': path,
            'width': video.width,
            'height': video.height,
            'fps': video.fps,
            'bitrate': video.bitrate,
            'numbered': numbered,
        }


def _counter(stats: MediaStats, key: Literal['frames', 'bytes', 'audio_ms']) -> float:
    if key == 'frames':
        return stats['frames']
    if key == 'bytes':
        return stats.get('bytes', 0)
    return stats.get('audio_ms', 0.0)


class _Counted(NamedTuple):
    driver: Driver
    pcs: list[int]

    async def stats(self) -> list[MediaStats]:
        return [await self.driver.media_stats(pc) for pc in self.pcs]


class _Endpoint(NamedTuple):
    driver: Driver
    pc: int

    async def stats(self) -> MediaStats:
        return await self.driver.media_stats(self.pc)


@dataclass(frozen=True)
class Window:
    """Stats at the start and the end of the measured window, and what the measured processes used meanwhile."""

    before: list[MediaStats]
    after: list[MediaStats]
    usage: list[Usage]
    lag_p95_ms: float | None
    bitrate_before: MediaStats
    bitrate_after: MediaStats

    @property
    def seconds(self) -> float:
        """The length of the window, by the clock of the stats' driver."""
        return self.after[0]['t'] - self.before[0]['t']

    def delta(self, key: Literal['frames', 'bytes', 'audio_ms']) -> float:
        """How much of a counter all the connections added in the window."""
        return sum(_counter(a, key) - _counter(b, key) for a, b in zip(self.after, self.before))

    @property
    def kbps(self) -> float:
        """The bitrate of the window."""
        before, after = self.bitrate_before, self.bitrate_after
        bits = (after.get('bytes', 0) - before.get('bytes', 0)) * 8
        return bits / (after['t'] - before['t']) / 1000

    def per_frame_ms(self, process: int) -> float:
        """The CPU of a measured process a frame of the window."""
        frames = self.delta('frames')
        if frames <= 0:
            return float('nan')
        return self.usage[process].cpu_seconds * 1000 / frames


async def _measure_warm(
    counted: _Counted, measured: list[Driver], *, rate: _Endpoint, warmup: float, seconds: float
) -> Window:
    await asyncio.sleep(warmup)
    await measured[0].probe()

    bitrate_before = await rate.stats()
    before = await counted.stats()
    for process in measured:
        process.sampler.start()
    await asyncio.sleep(seconds)
    usage = [process.sampler.stop() for process in measured]

    after = await counted.stats()
    bitrate_after = await rate.stats()
    lag = (await measured[0].probe()).get('lag_p95_ms')
    return Window(before, after, usage, lag, bitrate_before, bitrate_after)


def _video_run(window: Window, implementation: str) -> VideoRun:
    return {
        'fps': window.delta('frames') / window.seconds,
        'kbps': window.kbps,
        'cpu_ms_per_frame': window.per_frame_ms(0),
        'implementation': implementation,
        'latencies_ms': [],
        'sender_cpu_ms_per_frame': None,
    }


@contextlib.asynccontextmanager
async def _connection(library: str, log: IO[bytes], answering: str | None = None) -> AsyncGenerator[Connection, None]:
    async with pair(library, log, answering=answering) as (offerer, answerer):
        connection = Connection(offerer, answerer, trickle=True)
        try:
            yield connection
        finally:
            await connection.close()


async def _start_video(connection: Connection, case: Case, path: str, *, numbered: bool = False, remb: int = 0) -> None:
    await connection.create(codec=case.codec)
    await connection.offerer.video_send(connection.caller, case.source(path, numbered=numbered))
    await connection.answerer.media_sink(connection.callee, numbered=numbered, remb=remb)
    await connection.exchange()
    await connection.opened(track=True)


async def _receive(case: Case, plan: Plan, log: IO[bytes]) -> VideoRun:
    async with _connection(NEUTRAL, log, answering=case.library) as connection:
        await _start_video(connection, case, fixtures.encoded(case.video, case.codec))

        pion, measured = connection.offerer, connection.answerer
        counted = _Counted(measured, [connection.callee])
        rate = _Endpoint(pion, connection.caller)
        window = await _measure_warm(counted, [measured], rate=rate, warmup=plan.warmup, seconds=plan.measured)
        return _video_run(window, window.after[0]['implementation'])


async def _send(case: Case, plan: Plan, log: IO[bytes]) -> VideoRun:
    async with _connection(case.library, log, answering=NEUTRAL) as connection:
        await _start_video(connection, case, fixtures.raw(case.video), remb=case.video.bitrate)

        measured, pion = connection.offerer, connection.answerer
        counted = _Counted(pion, [connection.callee])
        rate = _Endpoint(pion, connection.callee)
        window = await _measure_warm(counted, [measured], rate=rate, warmup=plan.ramp_up, seconds=plan.measured)

        sent = await measured.media_stats(connection.caller)
        return _video_run(window, sent['implementation'])


def _write_to_read_ms(sent: MediaStats, window: Window) -> list[float]:
    written = dict(sent.get('numbers', []))
    start = window.before[0]['t']
    end = window.after[0]['t']
    read = [(number, time) for number, time in window.after[0].get('numbers', []) if start <= time <= end]
    return [(time - written[number]) * 1000 for number, time in read if number in written]


async def _call(case: Case, plan: Plan, log: IO[bytes]) -> VideoRun:
    async with _connection(case.library, log) as connection:
        await _start_video(connection, case, fixtures.raw(case.video), numbered=True)

        sender, receiver = connection.offerer, connection.answerer
        counted = _Counted(receiver, [connection.callee])
        rate = _Endpoint(sender, connection.caller)
        window = await _measure_warm(counted, [receiver, sender], rate=rate, warmup=plan.ramp_up, seconds=plan.measured)

        sent = await sender.media_stats(connection.caller)
        run = _video_run(window, window.after[0]['implementation'])
        run['latencies_ms'] = _write_to_read_ms(sent, window)
        run['sender_cpu_ms_per_frame'] = window.per_frame_ms(1)
        return run


async def _connect_audio_batches(offerer: Driver, answerer: Driver, streams: int) -> list[Connection]:
    path = fixtures.opus()

    async def add() -> Connection:
        connection = Connection(offerer, answerer, trickle=True)
        await connection.create()
        await offerer.audio_send(connection.caller, path)
        await answerer.media_sink(connection.callee)
        await connection.exchange()
        await connection.opened(track=True)
        return connection

    connections: list[Connection] = []
    while len(connections) < streams:
        batch = min(BATCH, streams - len(connections))
        connections += await asyncio.gather(*(add() for _ in range(batch)))
    return connections


async def _audio_window(case: Case, plan: Plan, log: IO[bytes], *, sending: bool) -> Window:
    if sending:
        offering, answering = case.library, NEUTRAL
    else:
        offering, answering = NEUTRAL, case.library

    async with pair(offering, log, answering=answering) as (offerer, answerer):
        connections = await _connect_audio_batches(offerer, answerer, case.streams)
        try:
            pcs = [connection.callee for connection in connections]
            measured = offerer if sending else answerer
            counted = _Counted(answerer, pcs)
            rate = _Endpoint(answerer, pcs[0])
            return await _measure_warm(counted, [measured], rate=rate, warmup=plan.warmup, seconds=plan.measured)
        finally:
            await asyncio.gather(*(connection.close() for connection in connections))


async def _audio(case: Case, plan: Plan, log: IO[bytes]) -> AudioRun:
    sending = case.kind == 'audio_send'
    window = await _audio_window(case, plan, log, sending=sending)

    expected_seconds = case.streams * window.seconds
    if sending:
        delivered = window.delta('frames') / (expected_seconds * OPUS_PACKETS_PER_SECOND)
    else:
        delivered = window.delta('audio_ms') / (expected_seconds * 1000)

    return {
        'cpu_percent_per_stream': window.usage[0].cpu_seconds / expected_seconds * 100,
        'delivered': delivered,
        'lag_p95_ms': window.lag_p95_ms,
    }


VIDEO_RUNS = {'video_receive': _receive, 'video_send': _send, 'video_call': _call}
AUDIO_KINDS = ('audio_receive', 'audio_send')


def _case(kind: str, library: str, *, codec: str, video: Video) -> Case:
    if kind == 'video_send':
        bitrate = min(video.bitrate, CEILINGS_OF_AIORTC_ENCODERS[codec])
        video = Video(video.width, video.height, video.fps, bitrate)
    return Case(kind, library, codec, video)


def _libraries_under_test(options: Options) -> list[str]:
    return [library for library in options.libraries if library in MEDIA_LIBRARIES and library != NEUTRAL]


def _every_case(options: Options, plan: Plan) -> list[Case]:
    cases: list[Case] = []
    for library in _libraries_under_test(options):
        for kind, codecs in CODECS_MEASURED.items():
            videos = plan.call_videos if kind == 'video_call' else plan.videos
            for codec in codecs.get(library, ()):
                cases += [_case(kind, library, codec=codec, video=video) for video in videos]
        cases += [Case(kind, library, streams=n) for kind in AUDIO_KINDS for n in plan.streams]
    return cases


def _selected_cases(options: Options, plan: Plan) -> list[Case]:
    return [case for case in _every_case(options, plan) if options.selects(case.label)]


def cases(options: Options) -> list[str]:
    """The name of every case of a run, selected or not."""
    return list(dict.fromkeys(case.label for case in _every_case(options, QUICK if options.quick else FULL)))


async def _none_if_driver_failed(run: Awaitable[Run]) -> Run | None:
    try:
        return await run
    except DriverError as error:
        print(f'  failed: {error}', file=sys.stderr)
        return None


async def _record(case: Case, plan: Plan, log: IO[bytes], *, results: Results) -> None:
    if case.kind in AUDIO_KINDS:
        audio = await _none_if_driver_failed(_audio(case, plan, log))
        results['audio'].setdefault(case.kind, {}).setdefault(case.name, []).append(audio)
    else:
        video = await _none_if_driver_failed(VIDEO_RUNS[case.kind](case, plan, log))
        results['video'].setdefault(case.kind, {}).setdefault(case.name, []).append(video)


def prepare(plan: Plan) -> None:
    """Generates every fixture of the plan up front, so that generating none competes with a case for the CPU."""
    fixtures.opus()
    for video in {*plan.videos, *plan.call_videos}:
        fixtures.raw(video)
    for video in plan.videos:
        for codec in CODECS_PION_SENDS:
            fixtures.encoded(video, codec)


def _ffmpeg_decode_ms(cases: Sequence[Case]) -> dict[str, float]:
    references: dict[str, float] = {}
    for case in cases:
        if case.kind == 'video_receive' and case.name not in references:
            path = fixtures.encoded(case.video, case.codec)
            references[case.name] = fixtures.ffmpeg_decode_ms(path, fixtures.SECONDS * case.video.fps)
    return references


async def run(options: Options) -> MediaResults:
    """Runs every case of the measured libraries; Pion is the neutral peer, whatever the libraries.

    Returns:
        The runs by library, and ffmpeg's reference decode times.
    """
    plan = QUICK if options.quick else FULL
    prepare(plan)
    cases = _selected_cases(options, plan)
    references = _ffmpeg_decode_ms(cases)

    results: dict[str, Results] = {library: {'video': {}, 'audio': {}} for library in _libraries_under_test(options)}
    shuffled = cases * options.repeat
    random.shuffle(shuffled)
    for case in shuffled:
        options.progress(f'media: {case.library} {case.kind} {case.name}')
        await _record(case, plan, options.log, results=results[case.library])

    order = list(dict.fromkeys(case.name for case in cases))
    return {'libraries': results, 'reference_ms': references, 'order': order}


@dataclass(frozen=True)
class Column(Generic[Run]):
    """A column of each library in a table: its title and its cell from the runs of a case."""

    title: str
    cell: Callable[[list[Run]], str]

    def render(self, runs: list[Run]) -> str:
        """The cell of the runs, or a dash without any."""
        return self.cell(runs) if len(runs) != 0 else '-'


def _succeeded(runs: list[Run | None]) -> list[Run]:
    return [run for run in runs if run is not None]


def _median_of(values: Iterable[float | None]) -> float:
    return median([value for value in values if value is not None])


def _kbps(runs: list[VideoRun]) -> float:
    return _median_of(run['kbps'] for run in runs)


def _fps(runs: list[VideoRun]) -> float:
    return _median_of(run['fps'] for run in runs)


def _cpu(runs: list[VideoRun]) -> float:
    return _median_of(run['cpu_ms_per_frame'] for run in runs)


def _audio_cpu(runs: list[AudioRun]) -> float:
    return _median_of(run['cpu_percent_per_stream'] for run in runs)


def _implementation(runs: list[VideoRun]) -> str:
    return runs[0]['implementation'] if len(runs) != 0 else '-'


def _fps_cell(runs: list[VideoRun]) -> str:
    return markdown.number(_fps(runs))


def _kbps_cell(runs: list[VideoRun]) -> str:
    return markdown.number(_kbps(runs), 0)


def _latency(runs: list[VideoRun]) -> str:
    return markdown.spread([latency for run in runs for latency in run['latencies_ms']])


def _cpu_cell(runs: list[VideoRun]) -> str:
    return markdown.number(_cpu(runs))


def _cpus(runs: list[VideoRun]) -> str:
    sender = markdown.number(_median_of(run['sender_cpu_ms_per_frame'] for run in runs))
    return f'{markdown.number(_cpu(runs))} / {sender}'


def _audio_cpu_cell(runs: list[AudioRun]) -> str:
    return markdown.number(_audio_cpu(runs), 2)


def _delivered_cell(runs: list[AudioRun]) -> str:
    delivered = _median_of(run['delivered'] for run in runs)
    return f'{delivered:.0%}'


def _lag_cell(runs: list[AudioRun]) -> str:
    return markdown.number(_median_of(run['lag_p95_ms'] for run in runs))


def _codec_columns(codec: str) -> list[Column[VideoRun]]:
    return [Column(codec, _implementation), Column('fps', _fps_cell), Column('kbps', _kbps_cell)]


VIDEO_COLUMNS: dict[str, list[Column[VideoRun]]] = {
    'video_receive': [*_codec_columns('decoder'), Column('CPU/frame (ms)', _cpu_cell)],
    'video_send': [*_codec_columns('encoder'), Column('CPU/frame (ms)', _cpu_cell)],
    'video_call': [
        *_codec_columns('decoder'),
        Column('latency p50 / p95 (ms)', _latency),
        Column('receiver / sender CPU/frame (ms)', _cpus),
    ],
}
AUDIO_COLUMNS: list[Column[AudioRun]] = [
    Column('CPU per stream (% of a core)', _audio_cpu_cell),
    Column('delivered', _delivered_cell),
    Column('loop lag p95 (ms)', _lag_cell),
]


def _table(
    by_library: dict[str, dict[str, list[Run | None]]],
    order: list[str],
    *,
    columns: Sequence[Column[Run]],
    compare: Callable[[list[Run]], float],
    reference: dict[str, float] | None = None,
) -> list[str]:
    names = list(by_library)
    others = [name for name in names if name != BASELINE]
    cases = [case for case in order if any(case in runs for runs in by_library.values())]

    rows: list[list[str]] = []
    for case in cases:
        runs = {name: _succeeded(by_library[name].get(case, [])) for name in names}
        cells = [column.render(runs[name]) for name in names for column in columns]
        rows.append([case, *_reference_cell(reference, case), *cells, *_vs_baseline(runs, others, compare)])

    header = [f'{name} {column.title}' for name in names for column in columns]
    compared_header = [f'{name}, % of {BASELINE}' for name in others]
    return markdown.table(['Case', *_reference_cell(reference), *header, *compared_header], rows)


def _vs_baseline(runs: dict[str, list[Run]], others: list[str], compare: Callable[[list[Run]], float]) -> list[str]:
    baseline_runs = runs.get(BASELINE, [])
    baseline = compare(baseline_runs) if len(baseline_runs) != 0 else float('nan')
    return [markdown.percent_of(compare(runs[name]), baseline) if len(runs[name]) != 0 else '-' for name in others]


def _reference_cell(reference: dict[str, float] | None, case: str | None = None) -> list[str]:
    if reference is None:
        return []
    return ['ffmpeg CPU/frame (ms)' if case is None else markdown.number(reference.get(case))]


def _video_runs(data: MediaResults, kind: str) -> dict[str, dict[str, list[VideoRun | None]]]:
    return {name: result['video'].get(kind, {}) for name, result in data['libraries'].items()}


def _audio_runs(data: MediaResults, kind: str) -> dict[str, dict[str, list[AudioRun | None]]]:
    return {name: result['audio'].get(kind, {}) for name, result in data['libraries'].items()}


def _video(data: MediaResults, kind: str, reference: dict[str, float] | None = None) -> list[str]:
    return _table(
        _video_runs(data, kind), data['order'], columns=VIDEO_COLUMNS[kind], compare=_cpu, reference=reference
    )


def _audio_table(data: MediaResults, kind: str) -> list[str]:
    return _table(_audio_runs(data, kind), data['order'], columns=AUDIO_COLUMNS, compare=_audio_cpu)


def libraries(data: MediaResults) -> list[str]:
    """The measured libraries in the results of a run."""
    return list(data['libraries'])


def merge(older: MediaResults, newer: MediaResults) -> MediaResults:
    """The results of two runs, a library's from the newer one if it has them."""
    return {
        'libraries': {**older['libraries'], **newer['libraries']},
        'reference_ms': {**older['reference_ms'], **newer['reference_ms']},
        'order': list(dict.fromkeys(older['order'] + newer['order'])),
    }


def render(data: MediaResults, libraries: dict[str, Hello]) -> list[str]:
    """The tables of the results: video received, sent, in a call, then audio received and sent."""
    del libraries
    lines = ['- Pion is the peer. CPU of the measured process; % below 100 is cheaper.', '']

    lines += [
        '### Video receive',
        '',
        '- ffmpeg: decoding the same file on one thread, for reference.',
        '',
        *_video(data, 'video_receive', data['reference_ms']),
    ]

    lines += [
        '### Video send',
        '',
        "- Caps lowered to aiortc's maximum (1.5 Mbps VP8, 3 Mbps H.264); read CPU with fps and kbps.",
        '',
        *_video(data, 'video_send'),
    ]

    lines += [
        '### Video call',
        '',
        '- Latency: a frame written to read. Each library sets its own bitrate: read CPU with kbps.',
        '',
        *_video(data, 'video_call'),
    ]

    lines += [
        '### Audio receive',
        '',
        '- One Opus stream a connection; delivered: audio read over real time.',
        '',
        *_audio_table(data, 'audio_receive'),
    ]

    lines += [
        '### Audio send',
        '',
        '- One tone a connection; delivered: packets Pion got over 50 a second.',
        '',
        *_audio_table(data, 'audio_send'),
    ]

    return lines


def _metric_by_case(
    by_library: dict[str, dict[str, list[Run | None]]], order: list[str], metric: Callable[[list[Run]], float]
) -> dict[str, dict[str, float]]:
    values: dict[str, dict[str, float]] = {}
    for case in order:
        for name, cases in by_library.items():
            runs = _succeeded(cases.get(case, []))
            if len(runs) != 0:
                values.setdefault(case, {})[name] = metric(runs)
    return values


def _video_values(
    data: MediaResults, kind: str, metric: Callable[[list[VideoRun]], float]
) -> dict[str, dict[str, float]]:
    return _metric_by_case(_video_runs(data, kind), data['order'], metric)


def _audio_values(data: MediaResults) -> dict[str, dict[str, float]]:
    values: dict[str, dict[str, float]] = {}
    for kind, verb in (('audio_receive', 'receive'), ('audio_send', 'send')):
        for case, value in _metric_by_case(_audio_runs(data, kind), data['order'], _audio_cpu).items():
            values[f'{verb}, {case}'] = value
    return values


def _videos_by_case(kind: str) -> dict[str, Video]:
    codecs = {codec for library_codecs in CODECS_MEASURED[kind].values() for codec in library_codecs}
    videos: dict[str, Video] = {}
    for plan in (QUICK, FULL):
        for video in plan.call_videos if kind == 'video_call' else plan.videos:
            for codec in codecs:
                case = _case(kind, '', codec=codec, video=video)
                videos[case.name] = case.video
    return videos


def _share_of_target(
    data: MediaResults, kind: str, *, metric: Callable[[list[VideoRun]], float], target: Callable[[Video], float]
) -> dict[str, dict[str, float]]:
    videos = _videos_by_case(kind)
    ratios: dict[str, dict[str, float]] = {}
    for case, by_library in _video_values(data, kind, metric).items():
        if case in videos:
            goal = target(videos[case])
            ratios[case] = {name: value / goal for name, value in by_library.items()}
    return ratios


def _latency_p50(runs: list[VideoRun]) -> float:
    return median([latency for run in runs for latency in run['latencies_ms']])


def figures(data: MediaResults) -> list[Figure]:
    """The charts of the CPU of each video kind, the latency of a call, and the CPU of audio."""
    cpu = 'Efficiency'
    return [
        Figure(
            'media-video-receive',
            'Video receive: CPU per frame',
            cpu,
            lower_is_better=True,
            values=_video_values(data, 'video_receive', _cpu),
        ),
        Figure(
            'media-video-send',
            'Video send: CPU per frame, under a bitrate cap',
            cpu,
            lower_is_better=True,
            values=_video_values(data, 'video_send', _cpu),
            details=(
                Detail(
                    'fps / source',
                    _share_of_target(data, 'video_send', metric=_fps, target=lambda video: video.fps),
                    of_target=True,
                ),
                Detail(
                    'kbps / cap',
                    _share_of_target(data, 'video_send', metric=_kbps, target=lambda video: video.bitrate / 1000),
                    of_target=True,
                ),
            ),
        ),
        Figure(
            'media-video-call',
            'Video call: receiver CPU per frame, at the bitrate each library chose',
            cpu,
            lower_is_better=True,
            values=_video_values(data, 'video_call', _cpu),
            details=(Detail('kbps', _video_values(data, 'video_call', _kbps)),),
        ),
        Figure(
            'media-video-latency',
            'Video call: latency p50',
            'Speed',
            lower_is_better=True,
            values=_video_values(data, 'video_call', _latency_p50),
        ),
        Figure('media-audio', 'Audio: CPU per stream', cpu, lower_is_better=True, values=_audio_values(data)),
    ]
