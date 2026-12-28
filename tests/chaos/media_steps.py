#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Steps of tracks, processors, generators and frames."""

from __future__ import annotations

import asyncio

import webrtc
from tests.chaos.pools import GeneratorWriter, ProcessorReader, State


class MediaSteps(State):
    """Steps of tracks, processors, generators and frames."""

    async def get_user_media(self) -> None:
        constraints = webrtc.MediaStreamConstraints(audio=True, video=True)
        stream = await webrtc.media_devices.get_user_media(constraints)
        self.tracks.extend(stream.get_tracks())

    async def stop_track(self) -> None:
        track = self.pick(self.tracks)
        if track is not None:
            track.stop()

    async def clone_track(self) -> None:
        track = self.pick(self.tracks)
        if track is not None:
            self.tracks.append(track.clone())

    async def toggle_track(self) -> None:
        track = self.pick(self.tracks)
        if track is not None:
            track.enabled = not track.enabled

    async def drop_track(self) -> None:
        self.drop(self.tracks)

    async def new_processor(self) -> None:
        track = self.pick(self.tracks)
        if track is None:
            return

        init = webrtc.MediaStreamTrackProcessorInit(track, max_buffer_size=self.random.randrange(4))
        processor = webrtc.MediaStreamTrackProcessor(init)
        track.on('ended', self.handler())
        self.processors.append(ProcessorReader(processor, processor.readable.get_reader()))

    async def read(self) -> None:
        picked = self.pick(self.processors)
        if picked is None:
            return

        try:
            result = await asyncio.wait_for(picked.reader.read(), 0.2)
        except asyncio.TimeoutError:
            return
        if not result.done:
            assert isinstance(result.value, (webrtc.VideoFrame, webrtc.AudioData))
            result.value.close()

    async def cancel_processor(self) -> None:
        picked = self.pick(self.processors)
        if picked is not None:
            await picked.reader.cancel()

    async def drop_processor(self) -> None:
        self.drop(self.processors)

    async def new_generator(self) -> None:
        if self.random.random() < 0.5:
            generator = webrtc.VideoTrackGenerator()
            self.generators.append(GeneratorWriter(generator.writable.get_writer(), 'video'))
            self.tracks.append(generator.track)
        else:
            generator = webrtc.MediaStreamTrackGenerator('audio')
            self.generators.append(GeneratorWriter(generator.writable.get_writer(), 'audio'))
            self.tracks.append(generator)

    async def write(self) -> None:
        picked = self.pick(self.generators)
        if picked is None:
            return

        writer, kind = picked
        if kind == 'video':
            width, height = self.random.choice([(2, 2), (33, 17), (320, 240)])
            chunk = webrtc.VideoFrame(
                bytes(width * height * 4),
                webrtc.VideoFrameBufferInit(format='RGBA', coded_width=width, coded_height=height, timestamp=0),
            )
        else:
            rate, channels = self.random.choice([(48000, 2), (8000, 1), (44100, 1), (1000, 1), (48000, 20)])
            frames = rate // 100
            chunk = webrtc.AudioData(
                webrtc.AudioDataInit(
                    format='s16',
                    sample_rate=rate,
                    number_of_frames=frames,
                    number_of_channels=channels,
                    timestamp=0,
                    data=bytes(frames * channels * 2),
                )
            )
        await writer.write(chunk)

    async def close_generator(self) -> None:
        picked = self.pick(self.generators)
        if picked is not None:
            await picked.writer.close()

    async def drop_generator(self) -> None:
        self.drop(self.generators)

    async def frame(self) -> None:
        fmt = self.random.choice(list(webrtc.VideoPixelFormat))
        width = self.random.randrange(1, 40)
        height = self.random.randrange(1, 40)
        init = webrtc.VideoFrameBufferInit(format=fmt, coded_width=width, coded_height=height, timestamp=0)
        frame = webrtc.VideoFrame(bytes(width * height * 8), init)

        options = self.random.choice([
            None,
            webrtc.VideoFrameCopyToOptions(format='RGBA'),
            webrtc.VideoFrameCopyToOptions(format='BGRX'),
        ])
        await frame.copy_to(bytearray(frame.allocation_size(options)), options)
        self.frames.append(frame)

    async def use_frame(self) -> None:
        frame = self.pick(self.frames)
        if frame is None:
            return

        def keep_a_clone() -> None:
            self.frames.append(frame.clone())

        use = self.random.choice([frame.close, keep_a_clone])
        use()

    async def pipe(self) -> None:
        track = self.pick([video for video in self.tracks if video.kind == 'video'])
        if track is None:
            return

        processor = webrtc.MediaStreamTrackProcessor(webrtc.MediaStreamTrackProcessorInit(track))
        generator = webrtc.VideoTrackGenerator()
        self.tracks.append(generator.track)
        transformed = processor.readable.pipe_through(webrtc.TransformStream())
        self.tasks.append(transformed.pipe_to(generator.writable))

    async def constraints(self) -> None:
        track = self.pick(self.tracks)
        if track is None:
            return

        track.get_settings()
        constraints = self.random.choice([
            webrtc.MediaTrackConstraints(width=320),
            webrtc.MediaTrackConstraints(frame_rate=5),
            webrtc.MediaTrackConstraints(width=webrtc.ConstrainULongRange(exact=7)),
        ])
        track.apply_constraints(constraints)

    async def stream(self) -> None:
        with self.workers_lock:
            tracks = self.random.sample(self.tracks, min(len(self.tracks), 2))
        stream = webrtc.MediaStream(tracks)
        if len(tracks) > 0 and self.random.random() < 0.5:
            stream.remove_track(tracks[0])
        stream.get_tracks()
