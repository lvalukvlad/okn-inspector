#!/usr/bin/env bash
# Снять живую базу с локального PostgreSQL 18 (порт 5433) и залить её
# в контейнер Postgres 18. Каталог .pgdata и старый том okn_pg не удаляются.
set -euo pipefail

cd "$(dirname "$0")/.."

# Docker Desktop может не видеть каталог корпуса на отдельном диске. Хостовый движок видит.
export DOCKER_CONTEXT=default

PG_BIN="${PG_BIN:-/usr/lib/postgresql/18/bin}"
DUMP="data/okn.dump"
MATERIALS_ROOT="${OKN_MATERIALS:-$(cd .. && pwd)/materials}"
PREFIX="${MATERIALS_ROOT%/}/"

if [[ ! -x "${PG_BIN}/pg_dump" ]]; then
  echo "Не найден ${PG_BIN}/pg_dump. Укажите PG_BIN." >&2
  exit 1
fi

if ! "${PG_BIN}/pg_isready" -h 127.0.0.1 -p 5433 >/dev/null 2>&1; then
  echo "Локальный PostgreSQL на 127.0.0.1:5433 не запущен. Сначала ./scripts/init_local_pg.sh" >&2
  exit 1
fi

mkdir -p data
echo "Снимаю дамп с 127.0.0.1:5433..."
"${PG_BIN}/pg_dump" -h 127.0.0.1 -p 5433 -U okn -d okn \
  --no-owner --no-acl --clean --if-exists -f "${DUMP}"

python3 - "${DUMP}" "${PREFIX}" <<'PY'
import pathlib
import sys

path, prefix = sys.argv[1:]
file = pathlib.Path(path)
file.write_text(file.read_text(encoding="utf-8").replace(prefix, ""))
PY

echo "Поднимаю Postgres в Docker. Сайт на время заливки останавливается."
docker compose stop web >/dev/null 2>&1 || true
docker compose up -d db

ready=0
for _ in $(seq 1 30); do
  if docker compose exec -T db pg_isready -U okn -d okn >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done

if [[ "${ready}" -ne 1 ]]; then
  echo "Контейнер базы не поднялся." >&2
  exit 1
fi

echo "Заливаю дамп в контейнер. Локальный кластер 5433 не изменяется."
docker compose exec -T db psql -U okn -d okn -v ON_ERROR_STOP=1 < "${DUMP}"
echo "База в Docker готова. Дальше: docker compose up --build -d"
