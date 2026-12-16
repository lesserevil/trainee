# Project Makefile.
#
# Targets are documented inline with `## ` comments so `make help` stays
# current as this file is customized.

.DEFAULT_GOAL := help

.PHONY: help init setup fmt fmt-check build test lint clean ext-version-check

PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
RUFF := $(if $(wildcard .venv/bin/ruff),.venv/bin/ruff,ruff)
RUFF_MISSING := command -v $(RUFF) >/dev/null 2>&1 || { echo "[$@] ruff not found - run 'make setup' or: uv pip install --python .venv/bin/python -e '.[dev]'"; exit 1; }

help: ## Show this help.
	@awk 'BEGIN {FS = ":.*?## "; printf "Usage: make <target>\n\nTargets:\n"} \
		/^[a-zA-Z_-]+:.*?## / {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}' \
		$(MAKEFILE_LIST)

init: ## Initialize local repo prerequisites.
	@set -e; \
	if [ ! -d .git ]; then \
		echo "[init] git init"; \
		git init; \
	else \
		echo "[init] git: already initialized"; \
	fi

setup: init ## Install trainee, browser/audio prerequisites, and required models.
	@sh scripts/setup.sh

fmt: ## Format all source files in place.
	@$(RUFF_MISSING)
	@$(RUFF) format .
	@$(RUFF) check --fix .

fmt-check: ## Check formatting without modifying files.
	@$(RUFF_MISSING)
	@$(RUFF) format --check .
	@$(RUFF) check .

build: ## Build the native audio helper and check Python bytecode compilation.
	@sh scripts/build_audio_helper.sh
	@$(PYTHON) -m compileall -q \
		browser content context model quiz config.py trainee.py

test: ## Run the test suite.
	@$(PYTHON) -m unittest discover -s tests -p 'test_*.py'

ext-version-check: ## Fail if extension/ changed without a manifest version bump.
	@$(PYTHON) scripts/check_extension_version.py

lint: ## Run static analysis / linters.
	@$(RUFF_MISSING)
	@$(RUFF) check .

clean: ## Remove build artifacts.
	@rm -rf .build
