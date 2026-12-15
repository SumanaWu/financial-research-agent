# Modified on 2026-11-17 for local study distribution; display names and nonessential project links adjusted. See MODIFICATIONS.md.
.PHONY: help config up down clean dev dev-web install test test-sandbox e2b-templates daytona-snapshots test-web test-bridge test-market-protocol test-chartkit test-all lint data-probe setup-db migrate venv-link

help: ## Show available targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-15s\033[0m %s\n", $$1, $$2}'

config: ## Interactive setup wizard (LLM, data, sandbox, web search/fetch)
	@bash scripts/configure.sh

# ---------------------------------------------------------------------------
# Python environments outside iCloud (macOS)
# ---------------------------------------------------------------------------
# With iCloud "Desktop & Documents" on, its File Provider sets UF_HIDDEN on every
# dot-named item under ~/Desktop and ~/Documents and on everything inside a
# dot-directory, .venv included, some 20 s after it is written, and again after
# a manual `chflags nohidden`. Python 3.13 skips hidden .pth files, so the
# editable installs vanish ("No module named ptc_agent"). On macOS the
# environments therefore live under VENV_HOME, outside the synced tree, and
# .venv is a symlink to the backend's, so a bare `uv run`, IDEs and
# .venv/bin/python keep working. `make VENV_HOME=` keeps them in the repository.
ifeq ($(shell uname -s),Darwin)
VENV_HOME ?= $(HOME)/.venvs/$(notdir $(CURDIR))-$(shell printf '%s' '$(CURDIR)' | shasum | cut -c1-8)
endif
uv_env = $(if $(VENV_HOME),UV_PROJECT_ENVIRONMENT=$(VENV_HOME)/$(1) )uv
UV = $(call uv_env,backend)

# A bare `uv` that has to recreate the environment replaces the symlink with a
# directory again; the next make target moves that directory aside, out of
# the repository, and restores the link.
venv-link: ## Point .venv at the backend environment outside iCloud (macOS; install, dev and test run it)
ifneq ($(VENV_HOME),)
	@mkdir -p "$(VENV_HOME)/backend"
	@if [ "$$(readlink .venv 2>/dev/null)" != "$(VENV_HOME)/backend" ]; then \
		if [ -d .venv ] && [ ! -L .venv ]; then \
			old="$(VENV_HOME)/replaced-$$(date +%Y%m%d-%H%M%S)"; mv .venv "$$old"; \
			echo "→ Moved the in-repository .venv to $$old (safe to delete)"; \
		fi; \
		ln -sfn "$(VENV_HOME)/backend" .venv; \
		echo "→ .venv now links to $(VENV_HOME)/backend, outside iCloud"; \
	fi
	@[ -x .venv/bin/python ] || echo "→ The backend environment is empty: run make install"
endif

# ---------------------------------------------------------------------------
# Docker Compose (full-stack)
# ---------------------------------------------------------------------------
up: _sandbox-prepare ## Start full stack (PROVIDER=docker|daytona|e2b)
	SANDBOX_PROVIDER=$(PROVIDER) docker compose up --build

down: ## Stop all Docker Compose services
	docker compose down

clean: down ## Stop everything and remove stale sandbox containers
	@echo "Removing stale sandbox containers..."
	@docker rm -f $$(docker ps -aq --filter "name=finworkbench-sandbox") 2>/dev/null || true
	@echo "Clean."

# Build sandbox image only when provider needs it (docker)
_sandbox-prepare:
ifeq ($(PROVIDER),docker)
	@echo "Building sandbox image for docker provider..."
	docker build -f Dockerfile.sandbox -t finworkbench-sandbox:latest .
endif

# ---------------------------------------------------------------------------
# Manual development (without Docker for backend/frontend)
# ---------------------------------------------------------------------------
install: venv-link ## Install all dependencies (backend + frontend + the CLI computers get; observability extra if .env enables OTel)
	@if [ -f .env ] && grep -qE "^OTEL_EXPORTER_OTLP_ENDPOINT=." .env; then \
		echo "→ OTEL_EXPORTER_OTLP_ENDPOINT set in .env — installing observability extra"; \
		$(UV) sync --group dev --extra test --extra observability; \
	else \
		echo "→ OTel endpoint unset — skipping observability extra (set OTEL_EXPORTER_OTLP_ENDPOINT in .env to enable)"; \
		$(UV) sync --group dev --extra test; \
	fi
	cd web && pnpm install
	cd cli && pnpm install --frozen-lockfile && pnpm build

dev: venv-link ## Start backend with hot-reload (requires DB + Redis running)
	$(UV) run python server.py --reload

dev-web: ## Start frontend dev server
	cd web && pnpm dev

# ---------------------------------------------------------------------------
# Testing
# ---------------------------------------------------------------------------
test: venv-link ## Run backend unit tests
	$(UV) run pytest tests/unit/ -v --tb=short

test-sandbox: venv-link _sandbox-prepare ## Run sandbox integration tests (PROVIDER=memory|docker|daytona|e2b)
	SANDBOX_TEST_PROVIDER=$(PROVIDER) $(UV) run pytest tests/integration/sandbox/ -v --tb=short

e2b-templates: venv-link ## Build the E2B sandbox templates for every resource tier
	$(UV) run python scripts/e2b_templates.py

daytona-snapshots: venv-link ## Build the Daytona sandbox snapshots for every resource tier
	$(UV) run python scripts/daytona_snapshots.py

test-web: ## Run frontend unit tests
	cd web && pnpm vitest run

BRIDGE := ../src/server/preview_proxy/bridge
test-bridge: ## Typecheck and test the preview page bridge against the viewer's protocol, on web's toolchain
	cd web && pnpm exec tsc -p $(BRIDGE) && pnpm exec tsc -p $(BRIDGE)/tsconfig.test.json && pnpm exec vitest run --root $(BRIDGE)

test-market-protocol: ## Run the market-protocol package suite in its own environment
	cd libs/market-protocol && $(call uv_env,market-protocol) run pytest -v --tb=short

test-chartkit: ## Run the chartkit package suite in its own environment
	cd libs/chartkit && $(call uv_env,chartkit) run pytest -v --tb=short

test-all: test test-web test-bridge test-market-protocol test-chartkit ## Run all tests (backend + frontend + page bridge + libs)
	$(MAKE) test-sandbox PROVIDER=memory

# ---------------------------------------------------------------------------
# Linting
# ---------------------------------------------------------------------------
lint: venv-link ## Run all linters (Ruff + ESLint)
	$(UV) run ruff check src/ libs/market-protocol/ libs/chartkit/
	cd web && pnpm lint

# ---------------------------------------------------------------------------
# Market data
# ---------------------------------------------------------------------------
data-probe: venv-link ## Probe provider entitlements and write data_routing.yaml (ARGS="--market cn --dry-run")
	$(UV) run python -m scripts.data_probe run $(ARGS)

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
setup-db: ## Start PostgreSQL + Redis in Docker and initialize tables
	./scripts/start_db.sh

migrate: venv-link ## Run database migrations
	$(UV) run alembic upgrade head

.PHONY: research-up research-down research-check
research-up: ## Start stable local Docker research stack without backend hot reload
	docker build -f Dockerfile.sandbox -t finworkbench-sandbox:latest .
	docker compose -f docker-compose.yml -f deploy/compose.research.yml up --build -d

research-down: ## Stop the research stack while preserving data volumes
	docker compose -f docker-compose.yml -f deploy/compose.research.yml down

research-check: ## Check Mac local research readiness without exposing credentials
	python3 scripts/research_check.py
