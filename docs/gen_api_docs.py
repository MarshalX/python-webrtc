#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Generates the API reference pages of docs/source/api from the modules of the package."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).parents[1] / 'python-webrtc' / 'python' / 'webrtc'
OUT = Path(__file__).parent / 'source' / 'api'

SECTIONS = {
    'interfaces': 'Interfaces',
    'models': 'Models',
}
BASES_OF_PUBLIC_CLASSES = ['models.closable', 'utils.dictionary']
TYPES_DOCUMENTED_WITH = {
    'runtime.event_target': ['runtime.handlers.Handler', 'runtime.handlers.AnyHandler'],
}

TITLES = {
    'enums': 'Enums',
    'exceptions': 'Exceptions',
    'streams': 'Streams',
    'openh264': 'OpenH264',
    'loopback': 'Loopback',
    'runtime.event_target': 'EventTarget',
    'interfaces.media_devices': 'MediaDevices',
    'interfaces.media_stream_track_processor': 'MediaStreamTrackProcessor',
    'interfaces.rtc_data_channel': 'RTCDataChannel',
    'interfaces.rtc_rtp_script_transform': 'RTCRtpScriptTransform',
    'interfaces.sframe_transform': 'SFrame transforms',
    'interfaces.track_generator': 'Track generators',
    'models.audio_data': 'AudioData',
    'models.blob': 'Blob',
    'models.dom_rect': 'DOMRectReadOnly',
    'models.events': 'Event objects',
    'models.media_track_constraints': 'Track constraints',
    'models.rtc_certificate': 'RTCCertificate',
    'models.rtc_configuration': 'RTCConfiguration',
    'models.rtc_encoded_frame': 'Encoded frames',
    'models.rtc_ice_candidate': 'RTCIceCandidate',
    'models.rtc_offer_answer_options': 'Offer and answer options',
    'models.rtc_session_description_init': 'RTCSessionDescriptionInit',
    'models.rtc_stats': 'Stats',
    'models.rtp_parameters': 'RTP parameters',
    'models.rtp_source': 'RTP sources',
    'models.sframe_transform_options': 'SFrame options',
    'models.video_color_space': 'VideoColorSpace',
    'models.video_frame': 'VideoFrame',
    'models.video_frame_init': 'VideoFrame options',
}


def _exported_names(tree: ast.Module) -> set[str]:
    for node in tree.body:
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == '__all__':
            return set(ast.literal_eval(node.value))
    msg = 'webrtc/__init__.py has no __all__'
    raise SystemExit(msg)


def _modules_documented_with_others() -> set[str]:
    return {name.rpartition('.')[0] for names in TYPES_DOCUMENTED_WITH.values() for name in names}


def documented_modules() -> list[str]:
    """The modules webrtc exports names of, and those of the base classes its public classes share."""
    tree = ast.parse((PACKAGE / '__init__.py').read_text(encoding='UTF-8'))
    exported = _exported_names(tree)
    modules = set(BASES_OF_PUBLIC_CLASSES)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            names = {alias.name for alias in node.names} & exported
            modules.update({node.module} if node.module and names else names)
    return sorted(modules - _modules_documented_with_others())


def public_classes(path: Path) -> list[str]:
    """The public classes a module defines."""
    tree = ast.parse(path.read_text(encoding='UTF-8'))
    return [node.name for node in tree.body if isinstance(node, ast.ClassDef) and not node.name.startswith('_')]


def title_of(module: str) -> str:
    """The title of the page of a module: its class, or a title of TITLES."""
    if module in TITLES:
        return TITLES[module]

    path = PACKAGE / f'{module.replace(".", "/")}.py'
    classes = public_classes(path)
    if len(classes) != 1:
        msg = f'add a title of webrtc.{module} to TITLES: it has the classes {classes}'
        raise SystemExit(msg)
    return classes[0]


def _heading(title: str) -> str:
    underline = '=' * len(title)
    return f'{title}\n{underline}\n'


def _page_of_module(module: str) -> str:
    directives = [f'.. automodule:: webrtc.{module}']
    directives.extend(f'.. autodata:: webrtc.{name}' for name in TYPES_DOCUMENTED_WITH.get(module, []))
    return '\n'.join([_heading(title_of(module)), '\n\n'.join(directives), ''])


def _index_of_section(title: str, docnames: list[str]) -> str:
    entries = '\n'.join(f'   {name}' for name in docnames)
    return f'{_heading(title)}\n.. toctree::\n   :maxdepth: 1\n\n{entries}\n'


def generated_pages() -> dict[str, str]:
    """The text of every generated page by its path in docs/source/api."""
    pages: dict[str, str] = {}
    names_by_section: dict[str, list[str]] = {section: [] for section in SECTIONS}
    for module in sorted(documented_modules(), key=lambda module: (title_of(module).lower(), module)):
        package, _, name = module.rpartition('.')
        if package in SECTIONS:
            names_by_section[package].append(name)
            pages[f'{package}/{name}.rst'] = _page_of_module(module)
        else:
            pages[f'{name}.rst'] = _page_of_module(module)

    for section, names in names_by_section.items():
        pages[f'{section}/index.rst'] = _index_of_section(SECTIONS[section], names)
    return pages


def main() -> None:
    """Replaces the pages of docs/source/api, except those written by hand, which are Markdown."""
    pages = generated_pages()

    for page in OUT.rglob('*.rst'):
        page.unlink()

    for name, text in pages.items():
        path = OUT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='UTF-8')


if __name__ == '__main__':
    main()
