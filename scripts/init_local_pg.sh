#!/usr/bin/env bash
# Локальный PostgreSQL-кластер без root, порт 5433.
# Использование: ./scripts/init_local_pg.sh
set -euo pipefail

PG_BIN="${PG_BIN:-/usr/lib/postgresql/18/bin}"
PGDATA="${PGDATA:-.pgdata}"
PGPORT="${PGPORT:-5433}"
PGUSER="${PGUSER:-okn}"
PGDATABASE="${PGDATABASE:-okn}"
LOG_FILE="${PGDATA}/postgres.log"

if [[ ! -x "${PG_BIN}/initdb" ]]; then
  echo "Не найден ${PG_BIN}/initdb. Укажите PG_BIN." >&2
  exit 1
fi

if [[ ! -d "${PGDATA}" ]]; then
  echo "Инициализирую кластер ${PGDATA}..."
  "${PG_BIN}/initdb" -D "${PGDATA}" -U "${PGUSER}" --auth=trust \
    --encoding=UTF8 --locale=C.UTF-8
fi

if ! "${PG_BIN}/pg_ctl" -D "${PGDATA}" status >/dev/null 2>&1; then
  echo "Запускаю PostgreSQL на порту ${PGPORT}..."
  "${PG_BIN}/pg_ctl" -D "${PGDATA}" \
    -o "-p ${PGPORT} -k /tmp -h 127.0.0.1" \
    -l "${LOG_FILE}" start
fi

for _ in {1..30}; do
  if "${PG_BIN}/pg_isready" -h 127.0.0.1 -p "${PGPORT}" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if ! "${PG_BIN}/pg_isready" -h 127.0.0.1 -p "${PGPORT}" >/dev/null 2>&1; then
  echo "PostgreSQL не поднялся. Лог: ${LOG_FILE}" >&2
  exit 1
fi

if ! "${PG_BIN}/psql" -h 127.0.0.1 -p "${PGPORT}" -U "${PGUSER}" -d postgres \
  -Atqc "SELECT 1 FROM pg_database WHERE datname='${PGDATABASE}'" | grep -q 1; then
  echo "Создаю базу ${PGDATABASE}..."
  "${PG_BIN}/createdb" -h 127.0.0.1 -p "${PGPORT}" -U "${PGUSER}" "${PGDATABASE}"
fi

echo "PostgreSQL готов."
echo "DATABASE_URL=postgresql+psycopg://${PGUSER}@127.0.0.1:${PGPORT}/${PGDATABASE}"
