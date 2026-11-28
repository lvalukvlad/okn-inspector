# OKN Inspector — Django-сервис анализа охранных обязательств

AI-сервис для инспекции государственной охраны объектов культурного наследия:

- **Django 5.2** — веб-интерфейс, auth, admin, формы, шаблоны;
- **PostgreSQL** — объекты, обязательства, документы, пользователи, сводки;
- **DeepSeek** — extraction и RAG-ответы (OpenRouter как резерв);
- **ChromaDB + FastEmbed** — локальный векторный поиск по документам;
- **human-in-the-loop** — draft → confirmed → сводки и риски.

Streamlit больше не используется: UI полностью на Django.

## Быстрый старт

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,rag]"

cp -n .env.example .env
```

Ключ `DEEPSEEK_API_KEY` для открытия сайта не нужен. Он нужен только для кнопки извлечения на карточке документа и для страницы чата.

Поднять локальный PostgreSQL без root и применить миграции. Скрипт слушает `127.0.0.1:5433`, база `okn`, пользователь `okn`, пароль пустой. Такой адрес уже стоит в настройках, в `.env` его менять не нужно.

```bash
./scripts/init_local_pg.sh
python manage.py migrate
python manage.py createsuperuser
```

Запустить сервис:

```bash
python manage.py runserver
```

Открыть http://127.0.0.1:8000/ и войти под созданным пользователем. Админка:
http://127.0.0.1:8000/admin/.

Проверить LLM:

```bash
python scripts/check_llm.py
```

Загрузить и проиндексировать учебный пример:

```bash
python manage.py index_docs examples/sample_obligation.txt --rebuild
```

Полный ingestion с extraction:

```bash
python manage.py ingest_document examples/sample_obligation.txt
```

## Страницы

- `/` — обзор: документы, объекты, обязательства, просрочки, ближайшие сроки.
- `/documents/` — загрузка и список документов.
- `/documents/<id>/` — карточка документа, обработка, draft-обязательства.
- `/objects/` — объекты с фильтрами по региону и типу.
- `/objects/<id>/` — карточка объекта.
- `/obligations/` — таблица обязательств с фильтрами по статусу, региону, типу и сроку.
- `/obligations/<id>/` — карточка: редактирование, подтверждение, отклонение, цитата.
- `/chat/` — RAG-чат с цитатами.
- `/summaries/` — генерация и скачивание Markdown-сводок.
- `/map/` — карта объектов: цвет по прогнозу, фильтры тип / регион / просрочка.
- `/calendar/` — месяц дедлайнов и таймер «осталось N дней».
- `/subscriptions/` — подписка на напоминания и журнал отправки.
- `/admin/` — расширенное управление, фильтры, CSV-экспорт, массовое подтверждение.
- `/health` — JSON health-check для мониторинга.

## Интерфейс

- дизайн-система в `static/css/app.css`: тёплая «архивная» палитра, тёмная тема, карточки, chips, таблицы;
- shell: sidebar, topbar, мобильные табы;
- переключатель light/dark в topbar, выбор сохраняется в `localStorage`;
- иконки — локальный SVG-спрайт в `templates/includes/icons.html`;
- без CDN и React: Django templates + CSS + небольшой `static/js/app.js`.

## Состояние и прогноз

В таблице обязательств есть колонки:

| Колонка | Поле |
|---|---|
| Тип/вид объекта | `HeritageObject.kind`, `object_type` |
| Состояние | `condition_level` + `condition_details` |
| Срок | `deadline` или `deadline_raw` («3–5 лет») |
| Прогноз | `forecast` + `forecast_reason` |

Прогноз пока считается прозрачными правилами, без ML:

- просрочено → критический;
- аварийное/руинированное состояние → критический;
- ≤ 7 дней → критический;
- неудовлетворительное состояние + срок ≤ 30 дней или без точного срока → неблагоприятный;
- ≤ 30 дней → умеренный;
- хорошее состояние и срок > 90 дней → благоприятный;
- нет данных → «Нет данных».

Пересчитать вручную:

```bash
python manage.py refresh_forecasts
```

Позже эти правила заменит риск-модель; поле и интерфейс останутся.

## Приоритеты и закрытие

Списки по умолчанию строятся как очередь инспектора:

| Ситуация | Ранг |
|---|---|
| просрочено | 0 |
| критический прогноз / аварийное состояние | 1 |
| дедлайн ≤ 7 дней | 2 |
| неблагоприятный прогноз / ≤ 30 дней | 3 |
| будущий дедлайн | 4 |
| без срока | 5 |
| выполнено / отклонено | скрыто по умолчанию |

Для объектов берётся самый критичный активный долг, затем количество просрочек,
критичных сроков и ближайшая дата. Внутри одного ранга выше идёт более ранний
срок, затем черновик, который нужно проверить инспектору.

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
python manage.py ask "Какие требования по фасаду?"
python manage.py ask "Что сказано про кровлю?" --retrieval-only
python manage.py generate_summary --status confirmed
python manage.py generate_summary --status all --output outputs/summary.md
python manage.py seed_demo
python manage.py send_reminders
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
- `heritage_obligation` — обязательства;
- `heritage_workitem` — график работ;
- `heritage_subscription`, `heritage_notification` — подписки и уведомления;
- `heritage_summary` — сводки;
- `heritage_extractionrun`, `heritage_riskscore` — аудит extraction и риски.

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
- `heritage/services/ingestion.py` — файл → Chroma + extraction → ORM.

Модель по умолчанию `intfloat/multilingual-e5-large` (~2,1 ГБ, скачивается один
раз в `.cache/fastembed`). Если не хватает ресурсов:

```dotenv
EMBEDDING_MODEL=sentence-transformers/paraphrase-multilingual-mpnet-base-v2
EMBEDDING_QUERY_PREFIX=
EMBEDDING_PASSAGE_PREFIX=
```

После смены модели обязательно `python manage.py index_docs data/ --rebuild`.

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
  management/commands/
    ingest_document.py
    index_docs.py
    ask.py
    generate_summary.py
  migrations/
templates/
  base.html
  heritage/
  registration/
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

Напоминания:

```bash
python manage.py send_reminders
```

Пороги: 30 дней, 7 дней, день срока, просрочка. Повтор того же порога не шлётся.
Кнопка «Отправить сейчас» в карточке пишет журнал всегда. Telegram — только если
в `.env` есть `TELEGRAM_BOT_TOKEN`, а в подписке указан chat id.

Кнопка «Сводка по фильтру» на списке обязательств берёт те же параметры, что таблица.

Прогноз по-прежнему правила инспектора, не статистическая модель.

## Что дальше

1. LLM-сводки поверх детерминированной сводки.
2. pgvector — если понадобится единый PostgreSQL-контур.
3. Планировщик `send_reminders` (cron) на сервере инспекции.
