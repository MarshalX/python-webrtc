#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The color space of a WebCodecs :obj:`webrtc.VideoFrame`."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from webrtc.enums import (
    VideoColorPrimaries,
    VideoColorPrimariesValue,
    VideoMatrixCoefficients,
    VideoMatrixCoefficientsValue,
    VideoTransferCharacteristics,
    VideoTransferCharacteristicsValue,
)
from webrtc.utils.dictionary import Dictionary
from webrtc.utils.names import Alias, alias
from webrtc.utils.webidl import optional_enum_member


@dataclass
class VideoColorSpace:
    """The color space of a frame, read from :attr:`webrtc.VideoFrame.color_space`. Unknown members are :obj:`None`.

    Frames received from a track carry no color space of their own and report BT.601 (``smpte170m``) with a
    limited range. That's the default of the software decoders.

    See :mdn:`VideoColorSpace`.

    Args:
        primaries (:obj:`webrtc.VideoColorPrimaries`, optional): The color primaries.
        transfer (:obj:`webrtc.VideoTransferCharacteristics`, optional): The transfer characteristics.
        matrix (:obj:`webrtc.VideoMatrixCoefficients`, optional): The matrix that converts between RGB and YUV.
        full_range (:obj:`bool`, optional): Whether samples span the full range of their bits. If not, they
            use the limited (studio) range.
    """

    primaries: VideoColorPrimaries | VideoColorPrimariesValue | None = None
    transfer: VideoTransferCharacteristics | VideoTransferCharacteristicsValue | None = None
    matrix: VideoMatrixCoefficients | VideoMatrixCoefficientsValue | None = None
    full_range: bool | None = None

    @classmethod
    def _from_init(cls, init: VideoColorSpaceInit | VideoColorSpace) -> VideoColorSpace:
        return cls(
            optional_enum_member(VideoColorPrimaries, init.primaries),
            optional_enum_member(VideoTransferCharacteristics, init.transfer),
            optional_enum_member(VideoMatrixCoefficients, init.matrix),
            None if init.full_range is None else bool(init.full_range),
        )

    def to_json(self) -> dict[str, str | bool | None]:
        """Serializes the color space.

        See :mdn:`VideoColorSpace/toJSON`.

        Returns:
            :obj:`dict`: The ``primaries``, ``transfer``, ``matrix`` and ``fullRange`` values.
        """
        return {
            'primaries': self.primaries,
            'transfer': self.transfer,
            'matrix': self.matrix,
            'fullRange': self.full_range,
        }

    #: Alias for :attr:`full_range`
    fullRange: ClassVar[Alias[bool | None]] = alias('full_range')
    #: Alias for :meth:`to_json`
    toJSON = to_json  # ruff: ignore[implicit-class-var-in-dataclass]


@dataclass
class VideoColorSpaceInit(Dictionary):
    """A color space passed to a new frame. A :obj:`VideoColorSpace` is accepted too.

    See :mdn:`VideoColorSpace/VideoColorSpace`.

    Args:
        primaries (:obj:`webrtc.VideoColorPrimaries`, optional): The color primaries.
        transfer (:obj:`webrtc.VideoTransferCharacteristics`, optional): The transfer characteristics.
        matrix (:obj:`webrtc.VideoMatrixCoefficients`, optional): The matrix that converts between RGB and YUV.
        full_range (:obj:`bool`, optional): Whether samples span the full range of their bits. If not, they
            use the limited (studio) range.
    """

    primaries: VideoColorPrimaries | VideoColorPrimariesValue | None = None
    transfer: VideoTransferCharacteristics | VideoTransferCharacteristicsValue | None = None
    matrix: VideoMatrixCoefficients | VideoMatrixCoefficientsValue | None = None
    full_range: bool | None = None

    #: Alias for :attr:`full_range`
    fullRange: ClassVar[Alias[bool | None]] = alias('full_range')


REC709 = VideoColorSpace(
    VideoColorPrimaries.bt709, VideoTransferCharacteristics.bt709, VideoMatrixCoefficients.bt709, full_range=False
)
SRGB = VideoColorSpace(
    VideoColorPrimaries.bt709, VideoTransferCharacteristics.iec61966_2_1, VideoMatrixCoefficients.rgb, full_range=True
)
# libwebrtc: frames carry no color space, and the software codecs use BT.601 by default
REC601 = VideoColorSpace(
    VideoColorPrimaries.smpte170m,
    VideoTransferCharacteristics.smpte170m,
    VideoMatrixCoefficients.smpte170m,
    full_range=False,
)
