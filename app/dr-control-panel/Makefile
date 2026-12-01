.DEFAULT_GOAL := help

.PHONY: help dev test build seed clean lint install format check

help: ## Show available commands
	@echo "DR Control Panel - Available Commands"
	@echo "======================================"
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}'

dev: ## Start the app locally with hot-reload
	.venv/bin/uvicorn main:app --reload --port 8000

test: ## Run pytest test suite
	.venv/bin/pytest tests/ -v

build: ## Build the Docker image
	docker build -t dr-control-panel .

seed: ## Run the database seed script
	python scripts/seed_data.py

install: ## Install dependencies into virtual environment
	python -m venv .venv
	.venv/bin/pip install -r requirements.txt
	.venv/bin/pip install -e ".[dev]"

lint: ## Run ruff linter
	.venv/bin/ruff check .

format: ## Auto-format code with ruff
	.venv/bin/ruff format .
	.venv/bin/ruff check --fix .

check: ## Run linter and tests together
	$(MAKE) lint
	$(MAKE) test

clean: ## Remove cached and generated files
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete 2>/dev/null || true
