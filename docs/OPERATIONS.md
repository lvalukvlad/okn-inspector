# Эксплуатация

## Запуск и остановка

```bash
# запуск
docker compose up -d
docker compose ps
curl http://127.0.0.1:8000/health

# остановка с сохранением данных
docker compose stop

# удалить контейнеры, но сохранить volume БД
docker compose down
```

Не используйте `docker compose down -v` без резервной копии: команда удаляет
volume PostgreSQL.

## Логи

```bash
docker compose logs -f web
docker compose logs -f db
```

Лог индексации:

```bash
docker compose exec web tail -f /app/data/uploads/index_corpus.log
```

## Индексация корпуса

```bash
docker compose exec -d web sh -c \
  "nice -n 10 python manage.py index_corpus >> /app/data/uploads/index_corpus.log 2>&1"
```

Команда:

- пропускает уже проиндексированные документы;
- распознаёт сканы через Tesseract;
- сохраняет прогресс после каждого документа;
- может работать днями.

Полезные флаги:

```bash
--limit 50        # только 50 документов
--doc-id ID       # один документ
--force           # переиндексировать уже готовые
--rebuild         # очистить Chroma и индексировать заново
```

После полного `--rebuild` поиск временно пуст, пока индекс не наполнится.

## Семантический поиск объектов

```bash
docker compose exec web python manage.py index_object_search
```

Кэш: `.cache/object_search.npz`. Если файла нет, поиск объектов работает как
обычный поиск по подстроке. В Docker этот файл не смонтирован отдельным volume:
после пересоздания контейнера выполните `index_object_search` заново или
скопируйте файл через `docker cp`.

## Резервное копирование

### БД

```bash
mkdir -p handover
docker compose exec -T db pg_dump -U okn -d okn -Fc \
  --no-owner --no-acl > handover/okn_$(date +%F).dump
sha256sum handover/okn_*.dump > handover/okn_$(date +%F).sha256
```

### Файлы

```bash
tar -czf handover/uploads_$(date +%F).tar.gz data/uploads
tar -czf handover/chroma_$(date +%F).tar.gz -C /srv/okn chroma
cp .cache/object_search.npz handover/object_search_$(date +%F).npz
```

Корпус и модель:

```bash
rsync -avh --progress /srv/okn/materials/corpus/ backup:/srv/okn/materials/corpus/
rsync -avh --progress /srv/okn/fastembed/ backup:/srv/okn/fastembed/
```

### Что передавать наставнику/на сервер

| Компонент | Обязателен | Комментарий |
|---|---|---|
| код из GitHub | да | ветка `main` |
| `okn.dump` | да | пользователи, объекты, обязательства |
| `data/uploads` | да, если есть загрузки | PDF, загруженные через интерфейс |
| `materials/corpus` | да, если нужны PDF и OCR | 15 ГБ |
| `chroma` | желательно | иначе поиск по документам пуст |
| `object_search.npz` | желательно | иначе семантический поиск объектов откатится к строке |
| `fastembed` | нет | можно скачать заново, 2,1 ГБ |
| `.env` | нет | создать на сервере, секреты передать отдельно |

Если Chroma не передана, а в БД документы помечены `indexed`, команда
`index_corpus` без `--rebuild` их пропустит. В таком случае нужен
`index_corpus --rebuild` или очистка статусов.

## Восстановление БД

```bash
docker compose stop web
docker compose exec -T db pg_restore -U okn -d okn \
  --clean --if-exists --no-owner --no-acl < okn.dump
docker compose up -d web
```

После восстановления проверьте `/health`, вход и количество документов.

## Обновление приложения

```bash
git pull origin main
docker compose build web
docker compose up -d web
curl http://127.0.0.1:8000/health
```

Индексация при пересоздании контейнера останавливается. Запустите её снова.

## Учётные записи

Создать администратора:

```bash
docker compose exec web python manage.py createsuperuser
```

Создать инспектора можно через `/admin/` → Users.
Пользователь меняет свой логин и пароль в `/profile/`.
При увольнении/передаче доступа деактивируйте учётку в админке.

## Диск и память

- PostgreSQL: volume `okn_pg18`;
- Chroma: каталог `OKN_CHROMA_HOST`;
- модель: `OKN_FASTEMBED_HOST`;
- корпус: `OKN_CORPUS`;
- uploads: `data/uploads`.

Если диск заполнен:

```bash
docker builder prune -f
docker image prune -f
df -h
```

Модель и Chroma лучше держать на отдельном диске, а не на системном.

## После перезагрузки

Контейнеры с `restart: unless-stopped` поднимаются сами. Индексация — отдельный
процесс, её нужно запустить вручную. Проверьте:

```bash
docker compose ps
curl http://127.0.0.1:8000/health
```

## Смена модели эмбеддингов

После изменения `EMBEDDING_MODEL` старый индекс несовместим. Нужно:

```bash
python manage.py index_corpus --rebuild
python manage.py index_object_search
```

Модель скачается в `EMBEDDING_CACHE_DIR`.

## Мониторинг

Минимальный набор:

- `/health` — сайт и БД;
- `docker compose ps` — контейнеры;
- лог индексации — прогресс и ошибки;
- свободное место на диске;
- бэкапы БД и Chroma.
