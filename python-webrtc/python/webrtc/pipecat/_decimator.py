#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Lowers the rate of audio by a whole factor."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from numpy.typing import NDArray

_PASSBAND_END_OVER_NYQUIST = 0.9
_FIRST_ALIAS_OVER_NYQUIST = 2 - _PASSBAND_END_OVER_NYQUIST

_ATTENUATION_DB = 60
_KAISER_ESTIMATE_MARGIN_DB = 2
_DESIGN_ATTENUATION_DB = _ATTENUATION_DB + _KAISER_ESTIMATE_MARGIN_DB


class Decimator:
    """Lowers the rate of 16-bit mono audio by a whole factor, a chunk at a time, through a polyphase low-pass.

    Args:
        factor: The input's rate over the output's, more than 1.
    """

    def __init__(self, factor: int) -> None:
        taps = low_pass(factor)
        self.delay_input_samples = (len(taps) - 1) // 2

        blocks = math.ceil(len(taps) / factor)
        window = blocks * factor
        padding_before_oldest = window - len(taps)
        taps_by_block = np.pad(taps, (padding_before_oldest, 0)).reshape(blocks, factor)

        self._phases = np.ascontiguousarray(taps_by_block.T)
        self._signal = np.zeros(window - 1, np.float32)

    def decimate(self, samples: NDArray[np.int16]) -> NDArray[np.int16]:
        """Decimates the next chunk of the stream, of any length.

        Args:
            samples: The chunk.

        Returns:
            The output up to the chunk's last sample.
        """
        signal = np.concatenate([self._signal, samples.astype(np.float32)])
        factor, blocks = self._phases.shape
        window = blocks * factor
        count = max((len(signal) - window) // factor + 1, 0)
        self._signal = signal[count * factor :]
        if count == 0:
            return np.zeros(0, np.int16)

        phases = signal[: (count + blocks - 1) * factor].reshape(-1, factor).T.copy()
        output = np.correlate(phases[0], self._phases[0], 'valid')
        for phase in range(1, factor):
            output += np.correlate(phases[phase], self._phases[phase], 'valid')
        _ = np.clip(output, -32768, 32767, out=output)
        return np.rint(output, out=output).astype(np.int16)


def low_pass(factor: int) -> NDArray[np.float32]:
    transition = math.pi * (_FIRST_ALIAS_OVER_NYQUIST - _PASSBAND_END_OVER_NYQUIST) / factor
    beta = 0.1102 * (_DESIGN_ATTENUATION_DB - 8.7)
    needed_length = math.ceil((_DESIGN_ATTENUATION_DB - 7.95) / (2.285 * transition)) + 1
    makes_half_sample_delay = needed_length % 2 == 0
    length = needed_length + 1 if makes_half_sample_delay else needed_length

    offsets = np.arange(length) - (length - 1) / 2
    sinc_cut_at_output_nyquist = np.sinc(offsets / factor) / factor
    taps = sinc_cut_at_output_nyquist * np.kaiser(length, beta)
    return taps.astype(np.float32)
