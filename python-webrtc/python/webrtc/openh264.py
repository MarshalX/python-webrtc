#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""H.264 through Cisco's OpenH264 binary, downloaded on request.

OpenH264 Video Codec provided by Cisco Systems, Inc.

:func:`install` downloads Cisco's prebuilt binary for macOS (x64, arm64), Linux (x64, arm64, glibc 2.34 or newer)
or Windows (x64), checks its SHA-256 and loads it. Cisco serves it over plain HTTP, so only that check proves that it's
the right file.

Cisco's patent license covers the binary only under the conditions of its license (see THIRD_PARTY_LICENSES.md).
The application must let its users enable and disable it, show :data:`NOTICE` where they do, and reproduce
:data:`LICENSE` where it presents licensing information.
"""

from __future__ import annotations

import asyncio
import bz2
import hashlib
import importlib.resources
import os
import platform
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import NamedTuple

import wrtc
from webrtc.runtime import lifetime

__all__ = ['LICENSE', 'NOTICE', 'VERSION', 'disable', 'install', 'isEnabled', 'is_enabled']

#: The OpenH264 release the extension is built against, and that :func:`install` downloads
VERSION = '2.6.0'

#: The text Cisco's license requires where users enable or disable H.264
NOTICE = 'OpenH264 Video Codec provided by Cisco Systems, Inc.'

#: Cisco's license of the binary, which applications must reproduce where they present licensing information
#:
#: :meta hide-value:
LICENSE = importlib.resources.files('webrtc').joinpath('openh264_license.txt').read_text(encoding='utf-8')

_URL = 'http://ciscobinary.openh264.org/'


class _Binary(NamedTuple):
    file_name: str
    sha256: str


_BINARIES = {
    ('darwin', 'arm64'): _Binary(
        file_name='libopenh264-2.6.0-mac-arm64.dylib',
        sha256='6db362ee5abdab572311aeadb96d3f44b0617d9a4a4b9f4db4cb5ac4d968da71',
    ),
    ('darwin', 'x64'): _Binary(
        file_name='libopenh264-2.6.0-mac-x64.dylib',
        sha256='38b2ed6d1d45b6a3e408c734173f2d67ab44a10d0e154ff3489b89877cd60e7e',
    ),
    ('linux', 'x64'): _Binary(
        file_name='libopenh264-2.6.0-linux64.8.so',
        sha256='27ab53323c110b76214c1c72222f459d17febbcd1e252136cadc292b0308d75b',
    ),
    ('linux', 'arm64'): _Binary(
        file_name='libopenh264-2.6.0-linux-arm64.8.so',
        sha256='a78aea7970150f46bcd3bb7994c9e6dd90bd7a9ea785920f5a73f6964e3fcda7',
    ),
    ('win32', 'x64'): _Binary(
        file_name='openh264-2.6.0-win64.dll',
        sha256='dab5f2a872777f9a58b69bfa9fbcf20d9f82f2d6ec91383fd70bff49bd34ac9f',
    ),
}

_OLDEST_GLIBC = (2, 34)
_READABLE_BY_EVERYONE = 0o644

# race: event loops of several threads may install at once
_install_lock = lifetime.fork_safe_lock()


def _platform() -> tuple[str, str]:
    system = 'linux' if sys.platform.startswith('linux') else sys.platform
    machine = platform.machine().lower()
    if machine in {'x86_64', 'amd64'}:
        machine = 'x64'
    elif machine == 'aarch64':
        machine = 'arm64'
    return system, machine


def _glibc() -> tuple[int, int] | None:
    try:
        version = os.confstr('CS_GNU_LIBC_VERSION')
    except (ValueError, OSError):
        return None
    if version is None or not version.startswith('glibc '):
        return None
    number = version.split()[1]
    major, minor = number.split('.')[:2]
    return int(major), int(minor)


def _dotted(version: tuple[int, int]) -> str:
    major, minor = version
    return f'{major}.{minor}'


def _check_glibc() -> None:
    glibc = _glibc()
    if glibc is not None and glibc >= _OLDEST_GLIBC:
        return
    found = f'glibc {_dotted(glibc)}' if glibc is not None else 'no glibc'
    msg = f"Cisco's OpenH264 binary needs glibc {_dotted(_OLDEST_GLIBC)} or newer, this system has {found}"
    raise RuntimeError(msg)


def _cache_dir() -> Path:
    own_directory = os.environ.get('WRTC_CACHE_DIR', '')
    if own_directory != '':
        return Path(own_directory)

    for variable in ('LOCALAPPDATA', 'XDG_CACHE_HOME'):
        shared_directory = os.environ.get(variable, '')
        if shared_directory != '':
            return Path(shared_directory, 'python-webrtc')
    return Path.home() / '.cache' / 'python-webrtc'


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as file:
            _ = file.write(data)
        # os: mkstemp makes a file that only its owner can read, and a cache may be shared
        temporary.chmod(_READABLE_BY_EVERYONE)
        _ = temporary.replace(path)
    except BaseException:
        temporary.unlink()
        raise


async def install(cache_dir: str | os.PathLike[str] | None = None, *, print_notice: bool = True) -> str:
    """Enables H.264, downloading Cisco's OpenH264 binary first if it isn't cached.

    OpenH264 Video Codec provided by Cisco Systems, Inc.

    Calling it is the opt-in Cisco's license requires, and it re-enables H.264 after :func:`disable`. Call it before
    creating peer connections, because the codecs of a connection are fixed when it's created. The download runs in a
    thread, so the event loop keeps running. It's skipped when the binary is already in the cache.

    Args:
        cache_dir (:obj:`str`, optional): The directory the binary is kept in. Defaults to ``openh264-<VERSION>`` in
            the cache directory. That is ``WRTC_CACHE_DIR``, else ``python-webrtc`` in ``LOCALAPPDATA`` or
            ``XDG_CACHE_HOME``, else ``~/.cache/python-webrtc``.
        print_notice (:obj:`bool`, optional): Whether to print :data:`NOTICE`. Pass :obj:`False` only when the
            application shows :data:`NOTICE` itself where its users enable and disable H.264, as Cisco's license
            requires.

    Returns:
        :obj:`str`: The version of the loaded binary.

    Raises:
        RuntimeError: If Cisco has no binary for this platform (on Linux, it needs glibc 2.34 or newer), or it can't
            be downloaded, doesn't match its SHA-256, or can't be loaded.
    """
    directory = Path(cache_dir) if cache_dir is not None else None
    version = await asyncio.to_thread(_load, directory)
    if print_notice:
        print(NOTICE)  # ruff: ignore[print]
    return version


def _load(cache_dir: Path | None) -> str:
    system, machine = _platform()
    binary = _BINARIES.get((system, machine))
    if binary is None:
        msg = f'Cisco provides no OpenH264 binary for {system}-{machine}'
        raise RuntimeError(msg)
    if system == 'linux':
        _check_glibc()

    directory = cache_dir if cache_dir is not None else _cache_dir() / f'openh264-{VERSION}'
    library = directory / binary.file_name
    with _install_lock:
        if not library.exists():
            archive = _cached_or_downloaded(directory / f'{binary.file_name}.bz2')
            _check_sha256(archive, binary)
            _atomic_write(library, bz2.decompress(archive))
        return wrtc.loadOpenH264(str(library))


def _cached_or_downloaded(cached: Path) -> bytes:
    if cached.exists():
        return cached.read_bytes()

    url = f'{_URL}{cached.name}'
    try:
        with urllib.request.urlopen(url, timeout=60) as response:  # ruff: ignore[suspicious-url-open-usage]
            data: bytes = response.read()
            return data
    except OSError as e:
        msg = f"Can't download {url}: {e}"
        raise RuntimeError(msg) from e


def _check_sha256(archive: bytes, binary: _Binary) -> None:
    actual = hashlib.sha256(archive).hexdigest()
    if actual != binary.sha256:
        msg = f'{binary.file_name}.bz2 has SHA-256 {actual}, expected {binary.sha256}'
        raise RuntimeError(msg)


def disable() -> None:
    """Stops offering H.264, until :func:`install` is called again.

    OpenH264 Video Codec provided by Cisco Systems, Inc.

    Connections created earlier keep their codecs. The binary stays in the cache.
    """
    wrtc.disableOpenH264()


def is_enabled() -> bool:
    """Whether H.264 through OpenH264 is offered to new connections.

    Returns:
        :obj:`bool`: :obj:`True` after :func:`install`, until :func:`disable`.
    """
    return wrtc.openH264Enabled()


#: Alias for :func:`is_enabled`
isEnabled = is_enabled
