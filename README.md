# OKN Inspector — Django-сервис анализа охранных обязательств

Сервис для инспекции государственной охраны объектов культурного наследия.
Сроки читает локальный текстовый слой и Tesseract. Облачный LLM выключен:
тексты приказов туда не отправлять. Чат `/chat/` и cloud extraction в показ не входят.

Демонстрационный запуск — Docker. В контейнер попадает живая база с порта 5433,
корпус PDF монтируется из `materials/` только на чтение.
Каталог корпуса задаётся `OKN_MATERIALS`; если `materials/corpus` — ссылка
на другой диск, путь к нему задаётся `OKN_CORPUS`. Оба параметра — в `.env`.
Домен и HTTPS подключаются позже.

## Как запустить показ

Порт 8000 должен быть свободен: остановите `runserver`, если он запущен.
Из каталога `OKN_project`:

```bash
./scripts/init_local_pg.sh
DOCKER_CONTEXT=default ./scripts/load_into_docker.sh
DOCKER_CONTEXT=default docker compose up --build -d
```

`DOCKER_CONTEXT=default` нужен, если Docker Desktop не видит каталог с корпусом
(например, он лежит на отдельном диске). Хостовый Docker видит и базу, и PDF.

`load_into_docker.sh` снимает дамп с локального PostgreSQL `127.0.0.1:5433`
и заливает его в контейнер Postgres 18. Каталог `.pgdata` скрипт не удаляет.
Повторный запуск заново снимает дамп и заменяет базу в контейнере.

Сайт: http://127.0.0.1:8000/. Вход — по учётной записи Django.
Первого пользователя создают командой `python manage.py createsuperuser`
или через админку; заказчик меняет свой логин и пароль на странице «Профиль».
Пять ошибок входа с одного адреса останавливают перебор на 15 минут.
Регистрации нет. Сессия живёт двое суток.
Postgres контейнера слушает только `127.0.0.1:5434`.
Если появятся IP или домен, их дописывают в `DJANGO_ALLOWED_HOSTS` в `.env`.

Остановить показ: `DOCKER_CONTEXT=default docker compose stop`.

Контейнеры запускаются с `restart: unless-stopped`: после перезагрузки хоста
сайт поднимается сам. Индексация Chroma — отдельный процесс, его после
перезагрузки нужно запустить снова (уже обработанные документы пропускаются).

## Локальная разработка без Docker

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,rag]"
cp -n .env.example .env
./scripts/init_local_pg.sh
python manage.py migrate
python manage.py runserver
```

Локальная база: `127.0.0.1:5433`, пользователь `okn`, пароль пустой.
Создайте учётную запись и войдите через `/login/`:

```bash
python manage.py createsuperuser
```

Кнопка «Выйти» завершает сеанс. Админка: http://127.0.0.1:8000/admin/.

Облачный LLM для показа выключен, приказы туда не отправлять. Проверка ключа — только если чат включают отдельно:

```bash
python scripts/check_llm.py
```

Загрузить и проиндексировать учебный пример для RAG:

```bash
python manage.py index_docs examples/sample_obligation.txt --rebuild
```

Полный ingestion с cloud extraction (нужен ключ):

```bash
python manage.py ingest_document examples/sample_obligation.txt
```

## Страницы в меню

- `/` — обзор: документы, объекты, обязательства, просрочки, ближайшие сроки.
- `/documents/` — загрузка и список документов.
- `/documents/<id>/` — карточка документа, локальное извлечение, сохранение приказа.
- `/search/` — локальный поиск по смыслу по проиндексированным приказам.
- `/objects/` — объекты с фильтрами по региону и типу.
- `/objects/<id>/` — карточка объекта.
- `/obligations/` — таблица обязательств с фильтрами по статусу, региону, типу и сроку.
- `/obligations/<id>/` — карточка: редактирование, выполнение, контрольный обход.
- `/map/` — карта объектов: цвет по срочности, фильтры по типу, региону и срокам.
- `/calendar/` — месяц дедлайнов и таймер «осталось N дней».
- `/notices/` — внутренние напоминания инспекции (светофор 30/20/просрочка).
- `/archive/` — приказы, утратившие силу или с истёкшим сроком действия.
- `/health` — JSON health-check для мониторинга.

## Вне меню (отложенный контур)

Страницы есть по прямому URL, в навигации не показаны:

- `/chat/` — RAG-чат с цитатами. Нужны `DEEPSEEK_API_KEY` (или OpenRouter) и индекс
  Chroma (`python manage.py index_corpus`). Без ключа форма покажет ошибку LLM.
- `/summaries/` — Markdown-сводки из PostgreSQL без LLM (`model_version=db-v1`).
  CLI: `python manage.py generate_summary`.

## Интерфейс

- дизайн-система в `static/css/app.css`: тёплая «архивная» палитра, тёмная тема, карточки, chips, таблицы;
- shell: sidebar, topbar, мобильные табы;
- переключатель light/dark в topbar, выбор сохраняется в `localStorage`;
- иконки — локальный SVG-спрайт в `templates/includes/icons.html`;
- без CDN и React: Django templates + CSS + небольшой `static/js/app.js`.

## Состояние объекта и контроль сроков

В таблице обязательств есть колонки:

| Колонка | Поле |
|---|---|
| Тип/вид объекта | `HeritageObject.kind`, `object_type` |
| Состояние | `condition_level` + `condition_details` |
| Срок | `deadline` или `deadline_raw` («3–5 лет») |

На карте метка «Без срока» значит: среди действующих приказов нет даты
ближайших работ (`deadline` пустой) — не путать с отсутствием приказа.

Срок действия приказа считается от даты приказа ровно пять лет, тем же числом.
Приказ от 01.12.2026 действует до 01.12.2031. Это колонка «Действует до».
29 февраля через пять лет становится 28 февраля. Конец календарного года
сюда не подставляется.

Если у проектных или производственных работ в приказе указан год или диапазон
лет без дня, календарная дата этих работ — 31 декабря последнего года периода.
Это срок работ, не срок действия приказа.

## Приоритеты и закрытие

Списки по умолчанию строятся как очередь инспектора:

| Ситуация | Ранг |
|---|---|
| Срок истёк | 0 |
| До срока осталось 0–20 дней | 1 |
| До срока осталось 21–30 дней | 2 |
| До срока осталось более 30 дней | 3 |
| Срок не установлен | 4 |
| Выполнено | 9 |

Приоритет объекта определяется по наиболее срочному действующему
обязательству, находящемуся в работе.

Внутри одного ранга обязательства сортируются по ближайшему сроку,
затем по статусу и дате создания.

Статус `completed` («Выполнено») ставится кнопкой в карточке или действием в
Django Admin. Закрытое обязательство получает `completed_at`/`completed_by`,
исчезает из просрочек, приоритетной очереди и сводок по активным.

Фильтры списка: статус, приоритет, «только активные / все / закрытые»,
регион, тип объекта, диапазон сроков и сортировка.

## Команды

```bash
python manage.py ingest_document путь/к/файлу.pdf
python manage.py ingest_document файл.pdf --no-extract
python manage.py index_docs data/ --rebuild
python manage.py index_corpus --limit 20
python manage.py index_corpus
python manage.py ask "Какие требования по фасаду?"
python manage.py ask "Что сказано про кровлю?" --retrieval-only
python manage.py generate_summary --status in_progress
python manage.py generate_summary --status all --output outputs/summary.md
python manage.py seed_demo
python manage.py geocode_objects
python manage.py index_object_search
python scripts/check_llm.py
```

`--retrieval-only` работает без LLM-ключа: только поиск по Chroma.

## DeepSeek

В `.env`:

```dotenv
LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=...
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_FALLBACK_MODEL=
DEEPSEEK_THINKING=false
```

Важно:

- `deepseek-flash` — актуальная модель с JSON Output;
- `DEEPSEEK_THINKING=false` обязателен для extraction/RAG: thinking mode тратит токены и игнорирует temperature;
- DeepSeek иногда возвращает пустой JSON — клиент повторяет запрос и не кэширует пустой ответ;
- fallback пустой, чтобы не уходить на дорогой `deepseek-v4-pro` без явного решения.

Переключение на OpenRouter:

```dotenv
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=...
PRIMARY_MODEL=google/gemini-2.5-flash
FALLBACK_MODEL=openai/gpt-4o-mini
```

## PostgreSQL

`DATABASE_URL`:

```dotenv
DATABASE_URL=postgresql://okn@127.0.0.1:5433/okn
```

Локальный кластер:

```bash
make pg-start
make pg-stop
```

Миграции:

```bash
python manage.py makemigrations heritage
python manage.py migrate
```

Основные таблицы Django:

- `heritage_document` — документы и статус индексации;
- `heritage_heritageobject` — объекты культурного наследия;
- `heritage_obligation` — обязательства / приказы;
- `heritage_staffnotice` — внутренние напоминания инспекции;
- `heritage_summary` — сводки;
- `heritage_extractionrun` — аудит cloud extraction;
- `heritage_workitem`, `heritage_riskscore` — заготовки под график и риск (admin only).

Связь с RAG: `Document.doc_id` совпадает с `doc_id` в metadata Chroma. Поэтому
цитата `doc_id/page` из RAG открывает нужный документ в Django.

## RAG

- `okn_core/chunking.py` — страницы, разделы, пронумерованные пункты;
- `okn_core/embeddings.py` — FastEmbed (ONNX, без torch);
- `okn_core/vector_store.py` — ChromaDB;
- `okn_core/rag.py` — ответ с проверкой цитат;
- `heritage/services/runtime.py` — singleton embedder/store, чтобы не грузить
  модель e5-large на каждый HTTP-запрос;
- `heritage/services/rag.py` — Django-обёртка;
- `heritage/services/ingestion.py` — файл → локальный preview / Chroma.

Модель по умолчанию — `intfloat/multilingual-e5-large` (~2,1 ГБ, 1024 измерения,
префиксы `query: ` / `passage: `). Она уже кешируется в `.cache/fastembed`.
Для лёгкого варианта:

```dotenv
EMBEDDING_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
EMBEDDING_QUERY_PREFIX=
EMBEDDING_PASSAGE_PREFIX=
```

После смены модели обязательно переиндексируйте корпус:
`python manage.py index_corpus --rebuild`.

## Структура

```
manage.py
config/
  settings.py
  urls.py
heritage/
  models.py
  admin.py
  forms.py
  views.py
  urls.py
  services/
    runtime.py
    ingestion.py
    rag.py
    summaries.py
    notices.py
  management/commands/
    ingest_document.py
    index_docs.py
    ask.py
    generate_summary.py
  migrations/
templates/
  base.html
  heritage/
static/
  css/app.css
  js/app.js
templates/includes/icons.html
okn_core/
  llm.py
  extraction.py
  chunking.py
  embeddings.py
  vector_store.py
  rag.py
  schemas.py
  io.py
scripts/
  check_llm.py
  eval_rag.py
  extract_demo.py
  init_local_pg.sh
tests/          # pytest для okn_core
```

## Тесты

```bash
make test
# или отдельно
pytest
python manage.py test heritage
```

Django-тесты используют отдельную тестовую БД PostgreSQL. Core-тесты не требуют
LLM-ключа.

## Обработка ошибок LLM

| Код | Что делает клиент |
|---|---|
| 401/403 | проверить ключ провайдера |
| 402 | пополнить баланс |
| 404 | проверить ID модели/fallback |
| 429 | retry с backoff |
| 5xx / timeout | retry, затем fallback |
| пустой JSON | повтор без кэша, затем ошибка |

## Безопасность и персональные данные

Для демо используйте публичные или обезличенные документы. DeepSeek — зарубежный
провайдер; отправка ФИО и адресов собственников из реальных охранных
обязательств требует согласования по 152-ФЗ. Для промышленной эксплуатации
предусматривайте локальный контур или российского провайдера.

Секреты — только в `.env` (не коммитится). Локальный PostgreSQL использует
trust-auth; для сервера — пароль и ограниченная роль. Перед production:
`DJANGO_DEBUG=false`, нормальный `DJANGO_SECRET_KEY`, `ALLOWED_HOSTS`, HTTPS.

## Демо-данные, карта, календарь, напоминания

```bash
python manage.py seed_demo
```

Команда создаёт 34 объекта Новгородской области с приблизительными координатами,
типами и сроками относительно сегодняшнего дня. Учебный текст для загрузки:

`examples/novgorod_demo_obligation.txt`

Карта (`/map/`) рисуется своим скриптом, без Leaflet и CDN. Тайлы
OpenStreetMap запрашиваются браузером; список объектов рядом работает без сети.
Календарь (`/calendar/`) — месячная сетка на шаблоне. Цвет — поле `urgency`.

Напоминания в меню (`/notices/`) — внутренний список `StaffNotice` по светофору
сроков. Внешняя доставка (Telegram/email) и страница подписок удалены.

Координаты для карты после загрузки PDF: `python manage.py geocode_objects`.
Семантический поиск объектов: `python manage.py index_object_search`.

## Что дальше

1. LLM-сводки поверх детерминированной сводки.
2. pgvector — если понадобится единый PostgreSQL-контур.
3. Вернуть чат/сводки в меню, когда будут ключ и индекс.
