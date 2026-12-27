#
#  Copyright 2022-2026 Ilya (Marshal) <https://github.com/MarshalX>. All rights reserved.
#
#  Use of this source code is governed by a BSD-style license
#  that can be found in the LICENSE.md file in the root of the project.
#

"""Grep-checkable cpp/NATIVE.md rules."""

from __future__ import annotations

import posixpath
import re
from typing import NamedTuple

from tests.helpers.process import ROOT

CPP_SRC = ROOT / 'python-webrtc' / 'cpp' / 'src'

DISPATCHER = frozenset({'utils/dispatcher.h', 'utils/dispatcher.cpp'})


THREAD_ANNOTATION = re.compile(
    r'[ \t]*\bRTC_(?:(?:PT_)?GUARDED_BY|RUN_ON|EXCLUSIVE_LOCKS_REQUIRED)\((?:[^()]|\([^()]*\))*\)'
)


def _paths_and_texts_of_sources() -> list[tuple[str, str]]:
    return [
        (path.relative_to(CPP_SRC).as_posix(), THREAD_ANNOTATION.sub('', path.read_text(encoding='utf-8')))
        for path in sorted(CPP_SRC.rglob('*'))
        if path.suffix in {'.cpp', '.h', '.mm'}
    ]


def _lines_matching(pattern: str, *, allowed: frozenset[str] = frozenset()) -> list[str]:
    matching: list[str] = []
    for relative, text in _paths_and_texts_of_sources():
        if relative in allowed:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if re.search(pattern, line) is not None:
                matching.append(f'{relative}:{number}: {line.strip()}')
    return matching


def test_only_the_dispatcher_takes_the_gil() -> None:
    """Only the Dispatcher enters Python."""
    offending = _lines_matching(
        r'gil_scoped_acquire|PyGILState_Ensure|PyThreadState_Ensure', allowed=frozenset({'utils/dispatcher.cpp'})
    )
    assert offending == [], 'the GIL is taken outside the Dispatcher:\n' + '\n'.join(offending)


def test_the_gil_is_released_through_gil_release() -> None:
    """Detaches go through gil_release."""
    offending = _lines_matching(
        r'gil_scoped_release|PyEval_SaveThread', allowed=frozenset({'utils/gil.h', 'utils/dispatcher.cpp'})
    )
    assert offending == [], 'the GIL is released outside gil_release:\n' + '\n'.join(offending)


def test_no_enum_locks_pybind11_at_exit() -> None:
    """A native_enum is destroyed at exit under pybind11's lock, which a thread that Python hung there may hold."""
    offending = _lines_matching(r'\bnative_enum\b')
    assert offending == [], 'a pybind11::native_enum is bound:\n' + '\n'.join(offending)


MEMBER_AT_THE_END_OF_A_LINE = re.compile(r'\b_\w+\s*(\{[^;]*\})?\s*(=[^;]*)?;\s*$')


def _is_dispatcher_wake(line: str) -> bool:
    return line.startswith('utils/dispatcher.h:') and line.endswith(' _wake;')


def test_no_python_object_is_held_natively() -> None:
    """No pybind11 members besides the Dispatcher's wake."""
    typed = _lines_matching(r'pybind11::(object|function|handle|buffer)\b')
    members = [line for line in typed if MEMBER_AT_THE_END_OF_A_LINE.search(line) is not None]
    offending = [line for line in members if not _is_dispatcher_wake(line)]
    assert offending == [], 'a Python object is a member of a native class:\n' + '\n'.join(offending)


def test_no_python_callable_is_held_natively() -> None:
    """Python callables stay out of native code."""
    offending = _lines_matching(r'(pybind11|py)::function\b', allowed=DISPATCHER)
    assert offending == [], 'a Python callable type is used outside the Dispatcher:\n' + '\n'.join(offending)


def test_no_native_callback_passes_a_python_object() -> None:
    """std::function never carries Python objects."""
    offending = _lines_matching(r'std::function<[^;]*pybind11::(object|function|handle)\b')
    assert offending == [], 'a std::function passes a Python object:\n' + '\n'.join(offending)


def test_wrappers_are_created_by_create_only() -> None:
    """NativeObjects come from NativeObject::Create."""
    derived = re.compile(r'public NativeObject<(\w+)>')
    classes: list[str] = sorted({name for _, text in _paths_and_texts_of_sources() for name in derived.findall(text)})
    assert len(classes) >= 20, classes

    names = '|'.join(classes)
    offending = _lines_matching(
        rf'std::make_shared<\s*({names})\s*>|std::shared_ptr<\s*({names})\s*>\s*\(\s*new\b',
        allowed=frozenset({'utils/native_object.h'}),
    )
    assert offending == [], 'a NativeObject is created outside NativeObject::Create:\n' + '\n'.join(offending)


def test_the_counter_of_native_objects_is_initialized_out_of_the_class() -> None:
    """MSVC reads T::kName in an in-class initializer before T is complete."""
    header = (CPP_SRC / 'utils' / 'native_object.h').read_text(encoding='utf-8')
    assert re.search(r'^    static AliveCounter _counter;$', header, flags=re.MULTILINE) is not None
    assert 'AliveCounter NativeObject<T>::_counter{T::kName};' in header


LEAVES = frozenset({'EncodedFrame'})

WHY_A_LEAF_MEMBER_ONLY_FREES_MEMORY = {
    'const bool': 'a value',
    'const uint64_t': 'a value',
    'std::mutex': 'unlocked once nothing references the leaf',
    'std::unique_ptr<webrtc::TransformableFrameInterface>': "libwebrtc's frames have implicit destructors over buffers",
}

LEAF_FORBIDDEN = r'BlockingCall|PostTask|Guard\(|Disarm\(|Dispatcher::|Emit\(|Registry<'

FIXTURES = frozenset({'testing.cpp'})

LEAF_MARKER = 'static constexpr bool kLeaf = true;'


class Leaf(NamedTuple):
    path: str
    bases: str
    body: str


def _text_up_to_the_closing_brace(text: str, start: int) -> str:
    depth = 1
    end = start
    while depth > 0:
        if text[end] == '{':
            depth += 1
        elif text[end] == '}':
            depth -= 1
        end += 1

    return text[start : end - 1]


def _leaves_by_name() -> dict[str, Leaf]:
    leaves: dict[str, Leaf] = {}
    for relative, text in _paths_and_texts_of_sources():
        if relative in FIXTURES:
            continue

        for marker in re.finditer(re.escape(LEAF_MARKER), text):
            last_class_before_the_marker = list(re.finditer(r'\bclass (\w+)\b([^;{]*)\{', text[: marker.start()]))[-1]
            name = last_class_before_the_marker.group(1)
            bases = ' '.join(last_class_before_the_marker.group(2).split())
            leaves[name] = Leaf(
                relative, bases, _text_up_to_the_closing_brace(text, last_class_before_the_marker.end())
            )

    return leaves


INITIALIZER = re.compile(r'(?<!operator)=(?!=)')


def _declarations(body: str) -> list[str]:
    code = re.sub(r'//[^\n]*|/\*.*?\*/', '', body, flags=re.DOTALL)
    while (inner := re.sub(r'\{[^{}]*\}', ';', code)) != code:
        code = inner

    statements = (re.sub(r'\b(public|protected|private)\s*:', '', statement) for statement in code.split(';'))
    declarations = (INITIALIZER.split(statement, maxsplit=1)[0] for statement in statements)

    return [' '.join(declaration.split()) for declaration in declarations if declaration.strip() != '']


END_OF_A_FUNCTION = re.compile(r'\)( ?(const|noexcept|override|final|&&?))*$')


def _types_of_data_members(body: str) -> list[str]:
    members: list[str] = []
    for declaration in _declarations(body):
        if re.match(r'(static|using|friend|typedef|template)\b', declaration) is not None:
            continue

        if END_OF_A_FUNCTION.search(declaration) is not None:
            continue

        member = re.fullmatch(r'(.+?[\s*&])(\w+)(\[[^\]]*\])?', declaration)
        assert member is not None, f'not parsed as a member: {declaration}'
        members.append(' '.join(member.group(1).split()))

    return members


def test_leaves_are_known() -> None:
    """Every kLeaf class is listed, marked the one way the tests find."""
    markers = _lines_matching(r'\bkLeaf\b', allowed=FIXTURES | {'utils/native_object.h'})
    offending = [line for line in markers if not line.endswith(f': {LEAF_MARKER}')]
    assert offending == [], f'kLeaf set otherwise than `{LEAF_MARKER}`:\n' + '\n'.join(offending)
    assert set(_leaves_by_name()) == LEAVES


def test_leaves_hold_only_values() -> None:
    """A leaf's implicit destructor frees memory only."""
    used: set[str] = set()
    for name, leaf in _leaves_by_name().items():
        assert leaf.bases == f': public NativeObject<{name}>', f'{leaf.path}: the leaf {name} derives from {leaf.bases}'
        assert re.search(rf'~{name}\s*\(', leaf.body) is None, f'{leaf.path}: the leaf {name} declares a destructor'

        members = _types_of_data_members(leaf.body)
        unknown = [member for member in members if member not in WHY_A_LEAF_MEMBER_ONLY_FREES_MEMORY]
        assert unknown == [], f'{leaf.path}: the leaf {name} holds members not known to only free memory: {unknown}'
        used.update(members)

    assert used == set(WHY_A_LEAF_MEMBER_ONLY_FREES_MEMORY), 'the parser no longer finds the members of the leaves'


def _without_suffix(path: str) -> str:
    return path.rsplit('.', 1)[0]


def test_leaves_dont_wait_or_post() -> None:
    """A leaf's sources don't wait, post, emit or register."""
    sources = _paths_and_texts_of_sources()
    for name, leaf in _leaves_by_name().items():
        stem = _without_suffix(leaf.path)
        for path, text in sources:
            if _without_suffix(path) == stem:
                matching = re.findall(LEAF_FORBIDDEN, text)
                assert matching == [], f'{path}: the leaf {name} waits, posts or registers: {matching}'


def test_waits_on_libwebrtc_threads_go_through_blocking_call_on() -> None:
    """Waits go through BlockingCallOn."""
    offending = _lines_matching(r'\bBlockingCall\(', allowed=frozenset({'utils/libwebrtc_thread.h'}))
    assert offending == [], 'a libwebrtc thread is waited for outside BlockingCallOn:\n' + '\n'.join(offending)


def test_no_check_is_compiled_out_of_every_build() -> None:
    """Every build defines NDEBUG, so RTC_DCHECK and assert never run."""
    offending = _lines_matching(r'\bRTC_DCHECK|\bassert\(')
    assert offending == [], 'use AssertRunsOn or AssertInSanitizerBuilds instead:\n' + '\n'.join(offending)


LAYERS_FROM_TOP_TO_BOTTOM = (
    'module',
    'testing',
    'functions',
    'interfaces',
    'codecs',
    'media',
    'models',
    'utils',
    'exceptions',
    'enums',
)


class Include(NamedTuple):
    source: str
    target: str


def _path_from_the_root_of_sources(source: str, quoted: str) -> str:
    beside = posixpath.normpath(posixpath.join(posixpath.dirname(source), quoted))
    return beside if (CPP_SRC / beside).is_file() else quoted


def _quoted_includes(source: str, text: str) -> list[Include]:
    quoted_paths = re.findall(r'^\s*#\s*(?:include|import)\s*"([^"]+)"', text, flags=re.MULTILINE)
    includes = [Include(source, _path_from_the_root_of_sources(source, quoted)) for quoted in quoted_paths]

    missing = [include for include in includes if not (CPP_SRC / include.target).is_file()]
    assert missing == [], f'includes of missing files: {missing}'
    return includes


def _bracketed_includes_of_project_files(source: str, text: str) -> list[Include]:
    bracketed_paths = re.findall(r'^\s*#\s*(?:include|import)\s*<([^>]+)>', text, flags=re.MULTILINE)
    return [Include(source, path) for path in bracketed_paths if (CPP_SRC / path).is_file()]


def _project_includes() -> list[Include]:
    includes: list[Include] = []
    for source, text in _paths_and_texts_of_sources():
        includes += _quoted_includes(source, text)
        includes += _bracketed_includes_of_project_files(source, text)
    return includes


def _index_of_the_layer(path: str) -> int:
    layer = _without_suffix(path.split('/', maxsplit=1)[0])
    assert layer in LAYERS_FROM_TOP_TO_BOTTOM, f'cpp/src/{path}: add {layer!r} to LAYERS_FROM_TOP_TO_BOTTOM'
    return LAYERS_FROM_TOP_TO_BOTTOM.index(layer)


def test_includes_go_down_the_layers() -> None:
    """A layer doesn't include the ones above it."""
    includes = _project_includes()
    assert len(includes) >= 200, includes

    upward = [
        f'{source} -> {target}'
        for source, target in includes
        if _index_of_the_layer(target) < _index_of_the_layer(source)
    ]
    assert upward == [], 'a native source includes a layer above its own:\n' + '\n'.join(upward)
