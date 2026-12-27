# Contributing

Contributions of any size are welcome. For bugs and features, [open an issue](https://github.com/MarshalX/python-webrtc/issues/new);
for questions, [start a discussion](https://github.com/MarshalX/python-webrtc/discussions/new).

## Development

Requires [uv](https://docs.astral.sh/uv/).

``` bash
make dev     # editable install into .venv, C++ is rebuilt on import when changed
make test    # run the test suite
make lint    # style, layers, sizes, comments and the public API, as CI checks them
make stub    # regenerate type stubs of the native module
make wheels  # build wheels for the current platform the same way CI does
```

## Code structure

`make lint` checks what a tool can: the layers (`[tool.importlinter]` in `pyproject.toml`), the sizes and comments
(`scripts/ratchet.py`) and the public API (`scripts/public_api.py`). The rest is here.

**Where code goes**

- A W3C object with a native part goes to `interfaces/`, a dictionary or a value to `models/`. C++ does the same.
- What decides when handlers run and what stays alive goes to `runtime/`.
- `aiortc/` and `pipecat/` use the library as its users do: through `import webrtc`.

**Splitting files**

- Split when a file has two reasons to change, not only when it reaches the limit: 400 lines of code, 250 for a class.
- Name the new module after what it does. No `helpers`, `common` or `misc`, and no modules that only re-export.
- A name with an underscore is used only in its file; `scripts/private_names.py` checks it. A module that is internal
  exports plain names. Keep them out of a module of the API reference, or the name becomes a part of the API.
- Moving code and changing it are separate pull requests.
- After a move, run `python3 scripts/ratchet.py --accept-growth`: it prints every larger number, and the diff has to show
  that the old file lost what the new ones got.

**Comments and exceptions**

- A comment means the code isn't clear yet: use a name, a type or a test instead. What code can't say stays as one line
  with its source: `libwebrtc:`, `spec:`, `cpython:`, `os:` or `race:`. Public docstrings and `#:` lines stay.
  A tag is honest if a reader can check the fact outside our code, and `race:` if it names the interleaving that breaks
  without the line below. What our code does, or why we chose it, gets a name or a test instead of a tag.
  `examples/` may explain more: the documentation shows these files whole, to people who learn from them.
- `scripts/ratchet.py` refuses every other comment. `scripts/ratchet.json` lists what was over the other limits before
  them, and how many tagged comments a file has. Its numbers only go down: run
  `python3 scripts/ratchet.py --update` after an improvement. If a file or a class has to grow, raise its number by hand
  and say why in `reasons`.
- `NOLINT` and `ruff: ignore` name the check and say why. The files copied from aiortc stay verbatim.

**Tests and speed**

- A test is in the folder of its topic: `tests/rtc_peer_connection`, `tests/media`, `tests/codecs`, `tests/network` and so on.
  Helpers are in `tests/helpers`, the rules of the repository in `tests/repo_rules`.
- Test through the public API. Use `wrtc._testing` and `LoopState` only for what users can't observe, like a race.
- Changed the public API on purpose? Run `python3 scripts/public_api.py --update` and commit the diff.
- Event delivery, data channels and frames are hot paths: compare speed with an interleaved A/B run and a control.
- Read `python-webrtc/cpp/NATIVE.md` before touching threads or lifetime.

## Building from sources (sdist)

- CMake 3.26 or higher
- A C++20 compiler: Clang on Linux (libwebrtc there is built against Chromium's libc++), Apple Clang on macOS, MSVC on Windows
- ~150 MB of free disk space

Nothing else has to be installed or configured manually: a prebuilt static libwebrtc for the target platform
(from [libwebrtc-bin](https://github.com/crow-misia/libwebrtc-bin)) is downloaded once, verified and unpacked
into a shared cache (`~/.cache/python-webrtc`, `%LOCALAPPDATA%\python-webrtc` on Windows or `$WRTC_CACHE_DIR`).
Only the headers in use are extracted and debug info is stripped, so it takes ~60 MB per platform.
Pass `-Ccmake.define.LIBWEBRTC_ROOT=/path/to/libwebrtc` to use your own libwebrtc build instead.

## Releasing

1. Bump `version` in `pyproject.toml` and run `uv lock`.
2. Push a `v<version>` tag. CI builds the sdist and wheels for every platform and publishes them to PyPI.

Publishing uses [trusted publishing](https://docs.pypi.org/trusted-publishers/): the PyPI project needs a
trusted publisher for this repository's `ci.yml` workflow, and the repository a `pypi` environment. No tokens needed.

## Updating WebRTC

The libwebrtc version and archive hashes are pinned in `cmake/libwebrtc.cmake`:

1. Set `LIBWEBRTC_VERSION` to a [libwebrtc-bin release](https://github.com/crow-misia/libwebrtc-bin/releases)
   and update the `LIBWEBRTC_SHA256_*` values (the release page lists a SHA256 digest per asset).
2. Refresh the Linux libc++ pins as described in [`cmake/libcxx/README.md`](cmake/libcxx/README.md).
3. Build and run the tests. On Linux, check whether `cmake/libwebrtc_linux_fixups.cpp` is still needed:
   remove it and see whether the module imports (it is linked with `-z now`, so missing symbols fail on import).
