#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""The pages docs/gen_api_docs.py writes for the API reference."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from docs import gen_api_docs

if TYPE_CHECKING:
    from pathlib import Path

TWO_CLASSES = 'class First: ...\n\n\nclass Second: ...\n'


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty package the pages are generated for."""
    (tmp_path / 'models').mkdir()
    monkeypatch.setattr(gen_api_docs, 'PACKAGE', tmp_path)
    monkeypatch.setattr(gen_api_docs, 'BASES_OF_PUBLIC_CLASSES', [])
    return tmp_path


def test_the_reference_has_the_generated_pages() -> None:
    pages = {
        path.relative_to(gen_api_docs.OUT).as_posix(): path.read_text(encoding='utf-8')
        for path in gen_api_docs.OUT.rglob('*.rst')
    }
    assert pages == gen_api_docs.generated_pages(), 'run `make gen` in docs/'


def test_the_index_lists_every_page_outside_the_sections() -> None:
    entries = (gen_api_docs.OUT / 'index.md').read_text(encoding='utf-8').splitlines()
    names = [page[: -len('.rst')] for page in gen_api_docs.generated_pages()]
    missing = [name for name in names if '/' not in name and name not in entries]
    assert missing == []


def test_a_public_module_of_several_classes_needs_a_title(package: Path) -> None:
    (package / '__init__.py').write_text("from .models.pair import First\n\n__all__ = ['First']\n", encoding='utf-8')
    (package / 'models' / 'pair.py').write_text(TWO_CLASSES, encoding='utf-8')
    with pytest.raises(SystemExit, match=r'add a title of webrtc\.models\.pair to TITLES'):
        gen_api_docs.generated_pages()


def test_a_module_whose_names_are_not_exported_has_no_page(package: Path) -> None:
    (package / '__init__.py').write_text('from .models.pair import First\n\n__all__ = []\n', encoding='utf-8')
    (package / 'models' / 'pair.py').write_text(TWO_CLASSES, encoding='utf-8')
    assert set(gen_api_docs.generated_pages()) == {'interfaces/index.rst', 'models/index.rst'}
