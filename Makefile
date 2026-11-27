.PHONY: install test test-core test-django check check-llm extract index ask eval pg-start pg-stop migrate makemigrations db-init ingest superuser refresh-forecasts run

install:
	pip install -e ".[dev,rag]"

test: test-core test-django

test-core:
	pytest

test-django:
	python3 manage.py test heritage

check:
	python3 manage.py check

check-llm:
	python3 scripts/check_llm.py

extract:
	python3 scripts/extract_demo.py examples/sample_obligation.txt

index:
	python3 manage.py index_docs examples/sample_obligation.txt --rebuild

ask:
	python3 manage.py ask "Какие требования по фасаду и в какой срок?"

eval:
	python3 scripts/eval_rag.py --retrieval-only

pg-start:
	./scripts/init_local_pg.sh

pg-stop:
	/usr/lib/postgresql/18/bin/pg_ctl -D .pgdata stop

migrate:
	python3 manage.py migrate

makemigrations:
	python3 manage.py makemigrations heritage

db-init:
	python3 manage.py migrate

superuser:
	python3 manage.py createsuperuser

ingest:
	python3 manage.py ingest_document examples/sample_obligation.txt

refresh-forecasts:
	python3 manage.py refresh_forecasts

run:
	python3 manage.py runserver
