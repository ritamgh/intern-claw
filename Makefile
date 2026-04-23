.PHONY: run test lint migrate env

run:
	python -m claw.main

test:
	pytest -v --tb=short

lint:
	ruff check . && ruff format --check .

format:
	ruff format . && ruff check --fix .

migrate:
	alembic upgrade head

migration:
	alembic revision --autogenerate -m "$(msg)"

env:
	conda env export --from-history > environment.yml
