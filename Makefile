-include .env
export

# Verifies code quality — check-only, no fixes (same command as CI)
.PHONY: lint
lint:
	@poetry run ruff check --no-fix .
	@poetry run ruff format --check .
	@poetry run basedpyright
	@poetry run docformatter --check $$(git ls-files '*.py')

# Applies all auto-fixes (ruff + docformatter)
.PHONY: format
format:
	@poetry run ruff format .
	@poetry run ruff check --fix .
	@poetry run docformatter --in-place $$(git ls-files '*.py')

# Activates the project configuration and logs in to gcloud
.PHONY: login
login:
	@gcloud config configurations activate $(PROJECT_ID)
	@gcloud auth application-default login

# Builds the Docker image
.PHONY: build
build:
	@CUMPLO_PYPI_TOKEN=$$(gcloud auth print-access-token) docker compose build cumplo-accountant

# Starts the Docker container
.PHONY: start
start:
	@docker compose up -d cumplo-accountant

# Stops the Docker container
.PHONY: down
down:
	@docker compose down

# Updates the common library
.PHONY: update-common
update-common:
	@rm -rf .venv
	@poetry cache clear --no-interaction --all cumplo-pypi
	@poetry update

# Runs every test, including those against the Firestore emulator
.PHONY: integration
integration:
	@docker start cumplo-firestore-emulator 2>/dev/null || docker run -d --name cumplo-firestore-emulator -p 8200:8200 \
		gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators gcloud emulators firestore start --host-port=0.0.0.0:8200
	@until curl -sf http://127.0.0.1:8200 >/dev/null; do sleep 1; done
	@FIRESTORE_EMULATOR_HOST=127.0.0.1:8200 poetry run pytest
