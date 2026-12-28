#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Keeps old addresses of the API reference working: a page that is gone, and a name that moved to another page.

Every old name leads to its new one, and so do its members. The build fails if the new name isn't documented.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sphinx.errors import ExtensionError

if TYPE_CHECKING:
    from docutils import nodes
    from sphinx.application import Sphinx

VIDEO_FRAME = 'webrtc.models.video_frame'
VIDEO_FRAME_INIT = 'webrtc.models.video_frame_init'

MOVED_NAMES = {
    'api/base': {'webrtc.base': 'webrtc.runtime.native_object'},
    'api/events': {
        'webrtc.utils.events.Handler': 'webrtc.runtime.handlers.Handler',
        'webrtc.utils.events.AnyHandler': 'webrtc.runtime.handlers.AnyHandler',
        'webrtc.utils.events': 'webrtc.runtime.event_target',
    },
    'api/models/dictionary': {'webrtc.models.dictionary': 'webrtc.utils.dictionary'},
    'api/models/events': {'webrtc.models.events.Event': 'webrtc.runtime.event.Event'},
    'api/models/rtc_stats': {'webrtc.models.rtc_stats.RTCStatsReport': 'webrtc.models.rtc_stats_report.RTCStatsReport'},
    'api/models/video_frame': {
        f'{VIDEO_FRAME}.DOMRectInit': 'webrtc.models.dom_rect.DOMRectInit',
        f'{VIDEO_FRAME}.DOMRectReadOnly': 'webrtc.models.dom_rect.DOMRectReadOnly',
        f'{VIDEO_FRAME}.PlaneLayout': f'{VIDEO_FRAME_INIT}.PlaneLayout',
        f'{VIDEO_FRAME}.VideoColorSpace': 'webrtc.models.video_color_space.VideoColorSpace',
        f'{VIDEO_FRAME}.VideoColorSpaceInit': 'webrtc.models.video_color_space.VideoColorSpaceInit',
        f'{VIDEO_FRAME}.VideoFrameBufferInit': f'{VIDEO_FRAME_INIT}.VideoFrameBufferInit',
        f'{VIDEO_FRAME}.VideoFrameCopyToOptions': f'{VIDEO_FRAME_INIT}.VideoFrameCopyToOptions',
        f'{VIDEO_FRAME}.VideoFrameInit': f'{VIDEO_FRAME_INIT}.VideoFrameInit',
        f'{VIDEO_FRAME}.VideoFrameMetadata': f'{VIDEO_FRAME_INIT}.VideoFrameMetadata',
    },
}

FOLLOW_MOVED_NAME = """<script>
(() => {
  const name = location.hash.slice(1);
  const moved = Object.entries(%(addresses)s).find(([old]) => name === old || name.startsWith(old + '.'));
  const address = moved ? moved[1] + name.slice(moved[0].length) : %(otherwise)s;
  if (address) location.replace(address);
})();
</script>
"""

REMOVED_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Moved</title>
<meta name="robots" content="noindex">
%(script)s<noscript><meta http-equiv="refresh" content="0; url=%(address)s"></noscript>
</head>
<body><a href="%(address)s">This page has moved.</a></body>
</html>
"""


def _page_of(app: Sphinx, name: str) -> str:
    documented = app.env.domains['py'].objects
    if name not in documented:
        msg = f'docs/moved_names.py leads to {name}, which has no place in the API reference'
        raise ExtensionError(msg)
    page: str = documented[name].docname
    return page


def _script(app: Sphinx, old_page: str, otherwise: str | None = None) -> str:
    addresses = {
        old_name: f'{app.builder.get_relative_uri(old_page, _page_of(app, new_name))}#{new_name}'
        for old_name, new_name in MOVED_NAMES[old_page].items()
    }
    return FOLLOW_MOVED_NAME % {'addresses': json.dumps(addresses), 'otherwise': json.dumps(otherwise)}


def follow_names_that_left_the_page(
    app: Sphinx, page: str, _template: str, context: dict[str, Any], _doctree: nodes.document | None
) -> None:
    """Adds the script to a page that is still there."""
    if page in MOVED_NAMES:
        context['metatags'] += _script(app, page)


def write_removed_pages(app: Sphinx, exception: Exception | None) -> None:
    """Writes a page that leads to the new one at every address that is gone."""
    if exception is not None or app.builder.name not in {'html', 'dirhtml'}:
        return

    for old_page in MOVED_NAMES.keys() - app.env.found_docs:
        first_new_name = next(iter(MOVED_NAMES[old_page].values()))
        address = app.builder.get_relative_uri(old_page, _page_of(app, first_new_name))
        file = Path(app.builder.get_outfilename(old_page))
        file.parent.mkdir(parents=True, exist_ok=True)
        script = _script(app, old_page, otherwise=address)
        file.write_text(REMOVED_PAGE % {'script': script, 'address': address}, encoding='utf-8')


def setup(app: Sphinx) -> dict[str, bool]:
    """Connects the handlers of the build events."""
    app.connect('html-page-context', follow_names_that_left_the_page)
    app.connect('build-finished', write_removed_pages)
    return {'parallel_read_safe': True, 'parallel_write_safe': True}
