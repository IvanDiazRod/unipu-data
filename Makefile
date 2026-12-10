.PHONY: help setup up down logs test test-all lint secret

help:            ## Show this help
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*##/ -/'

setup:           ## Create .env with random secrets (does nothing if it exists)
	python scripts/init_env.py

up: setup        ## Build and start the stack at http://localhost:8080
	docker compose up --build

down:            ## Stop the stack (data is kept; add -v to docker compose down to delete it)
	docker compose down

logs:            ## Follow the logs of every service
	docker compose logs -f

test:            ## Fast test suite
	cd backend && python -m pytest

test-all:        ## Everything, including slow performance tests
	cd backend && python -m pytest -m "slow or not slow" -s

lint:            ## Static checks
	cd backend && ruff check .

secret:          ## Print a random secret
	@python -c "import secrets; print(secrets.token_urlsafe(48))"
