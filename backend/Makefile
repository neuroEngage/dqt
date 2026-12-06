# Local development only. No deployment targets on purpose.
M ?=
PKG := $(if $(M),src/dq/$(M),src/dq)
TESTS := $(if $(M),tests/$(M),tests)

install:   ; pip install -e ".[dev]"
lint:      ; ruff check $(PKG) $(TESTS) && ruff format --check $(PKG) $(TESTS)
typecheck: ; mypy $(if $(M),-p dq.$(M),-p dq)
arch:      ; lint-imports
test:      ; pytest $(TESTS) -m "not pg and not slow" --cov=$(PKG) --cov-fail-under=85
test-pg:   ; pytest $(TESTS) -m pg          # needs DQ_TEST_PG_URL
security:  ; bandit -q -r src && pip-audit
# The gate every team must pass before reporting done:
check:     lint typecheck arch test
