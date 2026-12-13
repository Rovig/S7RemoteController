# Commandes du projet. `make check` doit être vert avant de considérer un travail terminé.
PY ?= .venv/bin/python

.PHONY: install check lint format test e2e demo

install:  ## environnement de développement (.venv) + Chromium pour les tests navigateur
	python3 -m venv .venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -r requirements-dev.txt
	$(PY) -m playwright install chromium

check: lint test e2e  ## tout : lint + format, tests Python (100 %), tests navigateur (100 % du JS)

lint:  ## erreurs probables et mise en forme (sans rien modifier)
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

format:  ## corrige ce qui peut l'être automatiquement
	$(PY) -m ruff check --fix .
	$(PY) -m ruff format .

test:  ## tests Python, couverture 100 % lignes et branches exigée (~10 s)
	$(PY) -m pytest --cov

e2e:  ## tests dans Chromium, couverture 100 % de app/static/app.js exigée (~1 min)
	$(PY) -m pytest -m e2e

demo:  ## serveur avec un faux S7 : http://localhost:8081
	$(PY) -m app.server --demo --port 8081 --no-gamepad
