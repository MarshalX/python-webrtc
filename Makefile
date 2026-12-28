.PHONY: dev test asan tsan ft fuzz hunt hunt-report coverage coverage-report stacks lint typecheck format format-check tidy stub wheels doc clean

# pinned to the clang-tidy of .github/scripts/tidy.sh
CLANG_FORMAT := uvx clang-format==22.1.8
# pinned so a new release can't break lint; bump pyrefly together with .github/workflows/ci.yml
RUFF := uvx ruff==0.17.1
PYREFLY := uvx pyrefly==1.3.2
# reads the sources without importing them
IMPORT_LINTER := PYTHONPATH=python-webrtc/python uvx --from import-linter==2.18 lint-imports --no-cache
# outside .venv, whose editable install builds the extension
PUBLIC_API := uv run --isolated --no-project --with typing_extensions==4.16.0 python scripts/public_api.py
CPP_SRC = $(shell find python-webrtc/cpp/src -name '*.cpp' -o -name '*.h' -o -name '*.mm')

# editable install; the extension is rebuilt automatically on import after C++ changes
dev:
	uv sync --group dev --no-install-project
	uv pip install --no-build-isolation -e . \
		-Ceditable.rebuild=true -Cbuild-dir=build/editable

test:
	uv run --no-sync pytest tests $(O)

# the tests against an ASan+UBSan build, natively on macOS (on Linux: .github/scripts/sanitizers.sh)
asan:
	.github/scripts/sanitizers-macos.sh $(O)

tsan:
	SANITIZE=thread .github/scripts/sanitizers-macos.sh $(O)

# the tests against a plain build with another interpreter, kept in build/ft: make ft [PY=3.15t] [B=build/ft] [O=...]
ft:
	SANITIZE=none PYTHON="$$(uv python find $(or $(PY),3.15t))" WRTC_SANITIZERS_BUILD_DIR="$(or $(B),build/ft)" \
		.github/scripts/sanitizers-macos.sh $(O)

# a target of tests/fuzz with Atheris in the Linux image, the build kept in build/fuzz: make fuzz T=video_frame O=-max_total_time=600
fuzz:
	docker run --rm -it --platform linux/amd64 -v "$(CURDIR):/src" -v "$(CURDIR)/build/fuzz:/tmp/wrtc-fuzz" \
		-e WRTC_CACHE_DIR=/tmp/wrtc-fuzz/cache -w /src \
		quay.io/pypa/manylinux_2_28_x86_64 .github/scripts/fuzz.sh $(T) $(O)

# the unattended bug hunt of scripts/debug/hunt, results in build/hunt/REPORT.md: make hunt H=8 [O='--until 07:30']
hunt:
	CMAKE_BUILD_PARALLEL_LEVEL=4 uv run --no-sync python -m scripts.debug.hunt --hours $(or $(H),8) $(O)

hunt-report:
	@cat build/hunt/REPORT.md

# make coverage [O='-k stats'], results in build/coverage
coverage:
	CMAKE_BUILD_PARALLEL_LEVEL=4 uv run --no-sync python -m scripts.debug.cover run $(O)

coverage-report:
	uv run --no-sync python -m scripts.debug.cover report

# native stacks of a process and its children: make stacks PID=1234 [O=--signal]
stacks:
	uv run --no-sync python -m scripts.debug.stacks $(PID) $(O)

lint: format-check
	$(RUFF) check
	$(RUFF) format --check
	$(IMPORT_LINTER)
	python3 scripts/ratchet.py
	python3 scripts/private_names.py
	$(PUBLIC_API) --check
	uv run --isolated --no-project --with pytest==9.1.1 python -m pytest -q -c /dev/null --noconftest -p no:cacheprovider \
		tests/repo_rules/test_api_docs.py

typecheck:
	$(PYREFLY) check

format:
	$(RUFF) check --fix
	$(RUFF) format
	$(CLANG_FORMAT) -i $(CPP_SRC)

format-check:
	@$(CLANG_FORMAT) --dry-run --Werror $(CPP_SRC)

# clang-tidy over the extension, see .clang-tidy
tidy:
	.github/scripts/tidy.sh $(O)

stub:
	uv run --no-sync pybind11-stubgen wrtc -o build/stubs
	cp build/stubs/wrtc.pyi stubs/wrtc/__init__.pyi
	# collections.abc.Buffer is 3.12+
	perl -pi -e 's/collections\.abc\.Buffer/typing_extensions.Buffer/g; s/^import typing$$/import typing\nimport typing_extensions/' stubs/wrtc/__init__.pyi

# wheels for the current platform, exactly as CI builds them
wheels:
	uvx cibuildwheel==4.2.1 --output-dir wheelhouse

doc:
	UV_PROJECT_ENVIRONMENT=build/docs-venv uv sync --frozen --only-group docs --python 3.13
	cd docs && make gen && make html SPHINXBUILD=../build/docs-venv/bin/sphinx-build

clean:
	rm -rf build dist wheelhouse
