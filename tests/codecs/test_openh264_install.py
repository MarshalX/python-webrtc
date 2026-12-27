#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Installing the OpenH264 library: the machines it exists for, its archive and what is refused."""

from __future__ import annotations

import asyncio
import bz2
import ctypes.util
import dataclasses
import re
import shutil
import sys
from typing import TYPE_CHECKING

import pytest

import webrtc
import wrtc
from tests.codecs.h264 import skip_if_openh264_is_unavailable
from tests.helpers.isolation import isolated
from tests.helpers.process import ROOT
from tests.helpers.timing import seconds

if TYPE_CHECKING:
    from pathlib import Path


def test_license_is_the_one_in_third_party_licenses() -> None:
    """The constant and THIRD_PARTY_LICENSES.md carry the same text, and the notice in it."""
    text = (ROOT / 'THIRD_PARTY_LICENSES.md').read_text(encoding='utf-8')
    fence = '```\n'
    first_lines = '\n'.join(webrtc.openh264.LICENSE.splitlines()[:2])
    start = text.index(fence + first_lines) + len(fence)
    section = text[start : text.index('\n```', start)]

    assert section == webrtc.openh264.LICENSE.rstrip()
    assert webrtc.openh264.NOTICE in webrtc.openh264.LICENSE


@pytest.mark.parametrize(
    ('version', 'error'),
    [
        ('glibc 2.28', 'needs glibc 2.34 or newer, this system has glibc 2.28'),
        (None, 'this system has no glibc'),
        ('glibc 2.34', None),
        ('glibc 2.41', None),
    ],
)
def test_refuses_a_glibc_older_than_the_library_needs(
    monkeypatch: pytest.MonkeyPatch, version: str | None, error: str | None
) -> None:
    """Cisco's Linux binaries need glibc 2.34, checked before anything is downloaded."""

    def confstr(name: str) -> str | None:
        assert name == 'CS_GNU_LIBC_VERSION'
        return version

    monkeypatch.setattr(webrtc.openh264.os, 'confstr', confstr, raising=False)

    if error is None:
        webrtc.openh264._check_glibc()
    else:
        with pytest.raises(RuntimeError, match=error):
            webrtc.openh264._check_glibc()


def test_refuses_a_system_that_cannot_tell_its_glibc(monkeypatch: pytest.MonkeyPatch) -> None:
    """A system that can't tell its C library counts as having no glibc."""

    def confstr(_name: str) -> str:
        msg = 'unrecognized configuration name'
        raise ValueError(msg)

    monkeypatch.setattr(webrtc.openh264.os, 'confstr', confstr, raising=False)

    with pytest.raises(RuntimeError, match='this system has no glibc'):
        webrtc.openh264._check_glibc()


def _binary() -> tuple[str, str]:
    binary = webrtc.openh264._BINARIES.get(webrtc.openh264._platform())
    if binary is None:
        pytest.skip('Cisco provides no OpenH264 binary for this platform')
    return binary


@pytest.fixture
def mirror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty stand-in for Cisco's server, so the tests download nothing."""
    directory = tmp_path / 'mirror'
    directory.mkdir()
    monkeypatch.setattr(webrtc.openh264, '_URL', directory.as_uri() + '/')

    def confstr(_name: str) -> str:
        return 'glibc 2.34'

    monkeypatch.setattr(webrtc.openh264.os, 'confstr', confstr, raising=False)
    return directory


@pytest.mark.parametrize(
    ('machine', 'name'), [('AMD64', 'x64'), ('x86_64', 'x64'), ('aarch64', 'arm64'), ('arm64', 'arm64')]
)
def test_machines_named_as_cisco_does(monkeypatch: pytest.MonkeyPatch, machine: str, name: str) -> None:
    """Windows, Linux and macOS name the same machines differently."""
    monkeypatch.setattr(webrtc.openh264.platform, 'machine', lambda: machine)

    _system, cisco_name = webrtc.openh264._platform()

    assert cisco_name == name


@pytest.mark.asyncio
async def test_install_on_a_machine_cisco_has_no_binary_for(monkeypatch: pytest.MonkeyPatch, mirror: Path) -> None:
    monkeypatch.setattr(webrtc.openh264.platform, 'machine', lambda: 'riscv64')

    with pytest.raises(RuntimeError, match=r'Cisco provides no OpenH264 binary for \w+-riscv64'):
        await webrtc.openh264.install(mirror.parent / 'cache')
    assert not webrtc.openh264.is_enabled()


def _junk_archive(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_bytes(bz2.compress(b'not OpenH264'))


@pytest.mark.asyncio
@pytest.mark.usefixtures('mirror')
async def test_install_rejects_an_archive_of_another_sha256(tmp_path: Path) -> None:
    """A cached archive is checked like a downloaded one."""
    name, sha256 = _binary()
    cache = tmp_path / 'cache'
    _junk_archive(cache / f'{name}.bz2')

    with pytest.raises(RuntimeError, match=rf'{re.escape(name)}\.bz2 has SHA-256 [0-9a-f]{{64}}, expected {sha256}'):
        await webrtc.openh264.install(cache, print_notice=False)
    assert [p.name for p in cache.iterdir()] == [f'{name}.bz2']
    assert not webrtc.openh264.is_enabled()


@pytest.mark.asyncio
async def test_install_downloads_a_missing_archive(tmp_path: Path, mirror: Path) -> None:
    """An error to get the archive says from where."""
    name, _ = _binary()
    url = re.escape(f'{mirror.as_uri()}/{name}.bz2')

    with pytest.raises(RuntimeError, match=f"Can't download {url}: "):
        await webrtc.openh264.install(tmp_path / 'cache', print_notice=False)

    _junk_archive(mirror / f'{name}.bz2')
    with pytest.raises(RuntimeError, match='has SHA-256'):
        await webrtc.openh264.install(tmp_path / 'cache', print_notice=False)
    assert not (tmp_path / 'cache' / name).exists()


@pytest.mark.asyncio
@pytest.mark.usefixtures('mirror')
@pytest.mark.parametrize(
    'location', [('WRTC_CACHE_DIR', ''), ('LOCALAPPDATA', 'python-webrtc'), ('XDG_CACHE_HOME', 'python-webrtc')]
)
async def test_install_caches_in_the_cache_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: tuple[str, str]
) -> None:
    """Without a directory, the binary goes where libwebrtc is cached."""
    variable, suffix = location
    name, _ = _binary()
    for other in ('WRTC_CACHE_DIR', 'LOCALAPPDATA', 'XDG_CACHE_HOME'):
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(variable, str(tmp_path))
    _junk_archive(tmp_path / suffix / f'openh264-{webrtc.openh264.VERSION}' / f'{name}.bz2')

    with pytest.raises(RuntimeError, match='has SHA-256'):
        await webrtc.openh264.install(print_notice=False)


@pytest.mark.asyncio
@pytest.mark.usefixtures('mirror')
async def test_install_rejects_a_file_that_isnt_a_library(tmp_path: Path) -> None:
    name, _ = _binary()
    library = tmp_path / name
    _ = library.write_bytes(b'not a library')

    with pytest.raises(RuntimeError, match=f"Can't load {re.escape(str(library))}: "):
        await webrtc.openh264.install(tmp_path, print_notice=False)
    assert not webrtc.openh264.is_enabled()


def test_load_rejects_a_library_without_openh264() -> None:
    """A library needs the OpenH264 entry points."""
    library = 'kernel32.dll' if sys.platform == 'win32' else ctypes.util.find_library('c')
    if library is None:
        pytest.skip('no C library found')

    with pytest.raises(RuntimeError, match='Not an OpenH264 library, no WelsCreateSVCEncoder'):
        wrtc.loadOpenH264(library)
    assert not webrtc.openh264.is_enabled()


@dataclasses.dataclass
class _Downloaded:
    version: str
    files: list[str]
    mode: int
    elsewhere: str


@isolated(timeout=seconds(120))
def _downloaded(directory: Path) -> _Downloaded:
    try:
        version = asyncio.run(webrtc.openh264.install(directory, print_notice=False))
    except RuntimeError as e:
        skip_if_openh264_is_unavailable(e)

    name, _ = _binary()
    files = sorted(p.name for p in directory.iterdir())
    mode = (directory / name).stat().st_mode & 0o777

    copy = directory / 'copy'
    copy.mkdir()
    _ = shutil.copy(directory / name, copy / name)
    with pytest.raises(RuntimeError) as elsewhere:
        asyncio.run(webrtc.openh264.install(copy, print_notice=False))
    return _Downloaded(version, files, mode, str(elsewhere.value))


def test_install_leaves_only_the_library(tmp_path: Path) -> None:
    """Only the library stays, readable by every user; once loaded, it can't be swapped for another."""
    result = _downloaded(tmp_path)

    assert result.version == webrtc.openh264.VERSION
    name, _ = _binary()
    assert result.files == [name]
    if sys.platform != 'win32':
        assert result.mode == 0o644
    assert result.elsewhere == f'OpenH264 is already loaded from {tmp_path / name}'
