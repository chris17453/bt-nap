# bt-pan build & release helpers.
#
# Standard release flow:
#   make clean build check          # produce sdist + wheel and validate metadata
#   make publish-test               # upload to TestPyPI (requires ~/.pypirc or env)
#   pip install -i https://test.pypi.org/simple/ bt-pan   # sanity-check
#   make publish                    # upload to real PyPI
#
# Twine reads credentials from ~/.pypirc, env vars (TWINE_USERNAME / TWINE_PASSWORD,
# or TWINE_PASSWORD as a __token__ API token), or interactively.

PY        ?= python3
PIP       ?= $(PY) -m pip
BUILD     ?= $(PY) -m build
TWINE     ?= $(PY) -m twine
DIST_DIR  := dist

.PHONY: help
help:
	@awk 'BEGIN {FS = ":.*##"; printf "Targets:\n"} /^[a-zA-Z_-]+:.*?##/ { printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

.PHONY: install-build-deps
install-build-deps:  ## Install/upgrade build + twine in the active environment
	$(PIP) install --upgrade build twine

.PHONY: dev-install
dev-install:  ## Editable install with dev extras (ruff, mypy, pytest)
	$(PIP) install -e ".[dev]"

.PHONY: clean
clean:  ## Remove build artifacts
	rm -rf $(DIST_DIR) build src/*.egg-info *.egg-info
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type d -name .pytest_cache -prune -exec rm -rf {} +
	find . -type d -name .ruff_cache -prune -exec rm -rf {} +

.PHONY: build
build: clean  ## Build sdist + wheel into ./dist
	$(BUILD)
	@ls -la $(DIST_DIR)

.PHONY: check
check:  ## Validate built artifacts with twine
	$(TWINE) check $(DIST_DIR)/*

.PHONY: verify-local
verify-local: build check  ## Install the wheel in a throwaway venv and smoke-test it
	@set -e; \
	tmp=$$(mktemp -d); \
	echo "[verify] venv: $$tmp"; \
	$(PY) -m venv $$tmp; \
	$$tmp/bin/pip install --quiet --upgrade pip; \
	$$tmp/bin/pip install --quiet $(DIST_DIR)/*.whl; \
	echo "[verify] btpan --version:"; $$tmp/bin/btpan --version; \
	$$tmp/bin/python -c "import btpan; print('[verify] import OK:', btpan.__version__)"; \
	rm -rf $$tmp; \
	echo "[verify] OK — safe to publish"

.PHONY: lint
lint:  ## Run ruff
	$(PY) -m ruff check src

.PHONY: typecheck
typecheck:  ## Run mypy
	$(PY) -m mypy src/btpan

.PHONY: test
test:  ## Run pytest
	$(PY) -m pytest

.PHONY: publish-test
publish-test: verify-local  ## Upload to TestPyPI (runs verify-local first)
	$(TWINE) upload --repository testpypi $(DIST_DIR)/*

.PHONY: publish
publish: verify-local  ## Upload to PyPI (runs verify-local first — be sure)
	$(TWINE) upload $(DIST_DIR)/*

.PHONY: tag
tag:  ## Create a git tag matching the version in pyproject.toml
	@v=$$(grep -E '^version' pyproject.toml | head -1 | sed -E 's/.*"([^"]+)".*/\1/'); \
	echo "tagging v$$v"; \
	git tag -a "v$$v" -m "release v$$v"; \
	echo "push with: git push origin v$$v"
