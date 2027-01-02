.PHONY: test test-cov lint-skills lint-code audit-deps test-evals test-all

DOCKER ?= $(shell if command -v podman >/dev/null 2>&1; then echo podman; else echo docker; fi)
OSV_SCANNER_IMAGE := ghcr.io/google/osv-scanner:v2.8.1
OSV_ALLOWED_LICENSES := MIT,MIT-0,Apache-2.0,BSD-2-Clause,BSD-3-Clause,ISC,PSF-2.0,Python-2.0,MPL-2.0,0BSD,Unlicense,CC0-1.0,BlueOak-1.0.0

PYTEST ?= $(shell if [ -x .venv/bin/pytest ] && .venv/bin/pytest --version >/dev/null 2>&1; then echo .venv/bin/pytest; elif command -v uv >/dev/null 2>&1; then echo "uv run pytest"; else echo "PYTHONPATH=.venv/lib/python3.12/site-packages:mcp-server:scripts python3 -m pytest"; fi)
COVERAGE ?= $(shell if [ -x .venv/bin/coverage ]; then echo .venv/bin/coverage; elif command -v uv >/dev/null 2>&1; then echo "uv run coverage"; else echo "python3 -m coverage"; fi)

test:
	$(PYTEST) -m "not llm_eval" -v

test-cov:
	$(COVERAGE) run --source=scripts,mcp-server -m pytest -m "not llm_eval" -q
	$(COVERAGE) json -o coverage.json
	$(COVERAGE) report --fail-under=80

lint-skills:
	$(PYTEST) tests/test_skill_and_rule_lint.py -v

lint-code:
	python3 scripts/code_validations.py --repo .

audit-deps:
	@if command -v osv-scanner >/dev/null 2>&1; then \
		osv-scanner scan source --config=osv-scanner.toml --licenses="$(OSV_ALLOWED_LICENSES)" -r .; \
	else \
		$(DOCKER) run --rm -v "$(CURDIR):/src:ro" $(OSV_SCANNER_IMAGE) scan source --config=/src/osv-scanner.toml --licenses="$(OSV_ALLOWED_LICENSES)" -r /src; \
	fi

test-evals:
	$(PYTEST) -m llm_eval -v -s

test-all:
	$(PYTEST) -v
