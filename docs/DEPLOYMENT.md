# Развёртывание на сервере

Инструкция для чистого Ubuntu/Debian-сервера. Для демонстрации на одной машине
достаточно раздела «Быстрый старт» в README.

## 1. Требования

- Ubuntu 22.04/24.04 или Debian 12+;
- Docker Engine и Docker Compose v2;
- 4–8 vCPU, 8–16 ГБ RAM;
- 50+ ГБ свободного диска;
- домен, направленный на сервер;
- открытые порты 80/443; порт 8000 и PostgreSQL наружу не открываются.

## 2. Код

```bash
git clone https://github.com/lvalukvlad/okn-inspector.git
cd okn-inspector
cp .env.example .env
```

## 3. Переменные окружения

Минимально для production:

```dotenv
DJANGO_SECRET_KEY=длинный-случайный-ключ
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=example.ru,www.example.ru
DJANGO_CSRF_TRUSTED_ORIGINS=https://example.ru,https://www.example.ru

OKN_MATERIALS=/srv/okn/materials
OKN_CORPUS=/srv/okn/materials/corpus
OKN_CHROMA_HOST=/srv/okn/chroma
OKN_FASTEMBED_HOST=/srv/okn/fastembed

EMBEDDING_MODEL=intfloat/multilingual-e5-large
EMBEDDING_QUERY_PREFIX="query: "
EMBEDDING_PASSAGE_PREFIX="passage: "
```

`DJANGO_SECRET_KEY` можно сгенерировать:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Не коммитьте `.env`.

## 4. Пароль PostgreSQL

В `docker-compose.yml` сейчас демонстрационный пароль `okn`. Для production
замените его до первого запуска:

```yaml
services:
  db:
    environment:
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
  web:
    environment:
      DATABASE_URL: postgresql://okn:${POSTGRES_PASSWORD}@db:5432/okn
```

и добавьте `POSTGRES_PASSWORD` в `.env`.

Если база уже создана, смените пароль внутри контейнера:

```bash
docker compose exec db psql -U okn -d okn \
  -c "ALTER USER okn WITH PASSWORD 'новый-пароль';"
```

После этого обновите `DATABASE_URL` и перезапустите `web`.

## 5. Данные

Создайте каталоги:

```bash
sudo mkdir -p /srv/okn/materials /srv/okn/chroma /srv/okn/fastembed
sudo chown -R "$USER":"$USER" /srv/okn
```

Перенесите:

```text
/srv/okn/materials/corpus   — корпус PDF, ~15 ГБ
/srv/okn/chroma             — Chroma, ~26 МБ (растёт)
/srv/okn/fastembed          — модель e5-large, ~2,1 ГБ
```

Пример `rsync`:

```bash
rsync -avh --progress /path/to/corpus/ user@server:/srv/okn/materials/corpus/
rsync -avh --progress /path/to/chroma/ user@server:/srv/okn/chroma/
rsync -avh --progress /path/to/fastembed/ user@server:/srv/okn/fastembed/
```

Модель можно не переносить: она скачается при первом поиске/индексации.
Корпус обязателен, если нужны PDF и OCR.

## 6. База данных

### Вариант А: восстановить дамп

Остановите веб, чтобы не было активных подключений:

```bash
docker compose up -d db
docker compose stop web
docker compose exec -T db pg_restore -U okn -d okn \
  --clean --if-exists --no-owner --no-acl < okn.dump
docker compose up -d web
```

### Вариант Б: пустая база

```bash
docker compose up -d db
docker compose run --rm web python manage.py migrate
docker compose run --rm web python manage.py createsuperuser
```

## 7. Запуск

```bash
docker compose build web
docker compose up -d
docker compose ps
curl http://127.0.0.1:8000/health
```

Ожидаемо:

```json
{"status": "ok", "database": true}
```

## 8. HTTPS

Поставьте Caddy или Nginx на хост. Пример Caddy:

```caddy
example.ru {
    reverse_proxy 127.0.0.1:8000
}
```

Пример Nginx:

```nginx
server {
    listen 80;
    server_name example.ru;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Для production включите:

- HTTPS и redirect с HTTP;
- secure-cookies;
- HSTS после проверки HTTPS;
- `DJANGO_CSRF_TRUSTED_ORIGINS` с `https://`.

## 9. Индексация

```bash
docker compose exec -d web sh -c \
  "nice -n 10 python manage.py index_corpus >> /app/data/uploads/index_corpus.log 2>&1"
```

Прогресс:

```bash
docker compose exec web tail -f /app/data/uploads/index_corpus.log
```

Полный OCR корпуса может занять дни. Сайт работает во время индексации.

Семантический поиск объектов:

```bash
docker compose exec web python manage.py index_object_search
```

## 10. Проверка после деплоя

- `/health` возвращает 200 и `database: true`;
- вход `owner` работает;
- открывается карточка документа и PDF;
- работает карточка обязательства;
- `/objects/?q=...` ищет объекты;
- `/map/` показывает точки;
- смена пароля в `/profile/` работает;
- в логах нет ошибок.

## 11. Обновление

```bash
git pull origin main
docker compose build web
docker compose up -d web
curl http://127.0.0.1:8000/health
```

Индексация при пересоздании контейнера останавливается; запустите её снова.
Уже обработанные документы пропускаются.

## 12. Откат

- Код: `git checkout <предыдущий-коммит>`, пересборка.
- БД: восстановить предыдущий дамп.
- Chroma: восстановить каталог из бэкапа или переиндексировать.

Перед обновлением делайте дамп БД и копию Chroma.

## 13. Частые проблемы

| Симптом | Причина | Решение |
|---|---|---|
| `docker compose ps` пуст | другой Docker-контекст | `DOCKER_CONTEXT=default` или переключить контекст |
| `connection refused` к БД | контейнер не запущен | `docker compose up -d db` |
| `password authentication failed` | неверный `POSTGRES_PASSWORD` | проверить `.env` и `DATABASE_URL` |
| Поиск пуст | Chroma пустая или не смонтирована | проверить `OKN_CHROMA_HOST`, запустить индексацию |
| Нет PDF | не перенесён корпус | проверить `OKN_CORPUS` и `source_path` |
| Модель не скачивается | нет доступа к HuggingFace | перенести `fastembed` с рабочей машины |
| Диск заполнен | Chroma/модель на системном диске | перенести на отдельный диск, почистить build cache |
