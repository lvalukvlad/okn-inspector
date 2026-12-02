# ОКН.Инспектор

Django-сервис учёта охранных обязательств объектов культурного наследия.
Помогает инспектору читать приказы, проверять сроки, вести карточки объектов
и искать объекты по смыслу, не отправляя тексты приказов в облако.

> Статус: рабочая версия для пилота. Лицензия — proprietary, см. [LICENSE](LICENSE).

## Содержание

- [О проекте](#о-проекте)
- [Возможности](#возможности)
- [Что здесь ИИ](#что-здесь-ии)
- [Архитектура](#архитектура)
- [Стек](#стек)
- [Структура репозитория](#структура-репозитория)
- [Быстрый старт в Docker](#быстрый-старт-в-docker)
- [Конфигурация](#конфигурация)
- [Учётные записи](#учётные-записи)
- [Данные и хранилища](#данные-и-хранилища)
- [Индексация и поиск](#индексация-и-поиск)
- [Команды](#команды)
- [Локальная разработка](#локальная-разработка)
- [Тесты](#тесты)
- [Развёртывание на сервере](#развёртывание-на-сервере)
- [Резервное копирование](#резервное-копирование)
- [Безопасность](#безопасность)
- [Ограничения](#ограничения)
- [Документация](#документация)
- [Лицензия](#лицензия)

## О проекте

Сервис предназначен для инспекции государственной охраны объектов культурного
наследия. Он не заменяет инспектора: программа читает PDF, предлагает
заполненную карточку и расчёт сроков, а решение и сохранение остаются за
человеком.

Основные принципы:

- обработка документов и эмбеддингов — локально;
- облачная LLM не обязательна и по умолчанию не используется;
- автоматические данные показываются в предпросмотре до сохранения;
- юридические решения принимает инспектор, а не модель.

## Возможности

- загрузка PDF до 100 МБ;
- чтение текстового слоя PDF, при его отсутствии — OCR через Tesseract;
- извлечение номера и даты приказа, регистрационного номера, названия объекта,
  адреса, категории, вида и сроков работ;
- расчёт срока действия приказа и ближайшего срока работ;
- карточки объектов, обязательств и работ;
- статусы: в работе, выполнено, утратило силу, истёк срок;
- карта объектов с координатами;
- календарь сроков и внутренние напоминания;
- архив утративших силу и истёкших приказов;
- семантический поиск объектов по названию и адресу;
- локальный Chroma-индекс документов и опциональный RAG-чат с цитатами;
- учётные записи Django, роли, смена логина и пароля;
- административная панель.

## Что здесь ИИ

| Компонент | Что делает | Технология | Облако |
|---|---|---|---|
| OCR | Распознаёт PDF без текстового слоя | Tesseract `rus+eng` | Нет |
| Извлечение реквизитов | Номер, дата, адрес, регистрация, сроки | Правила и регулярные выражения | Нет |
| Семантический поиск объектов | Ищет объекты по смыслу названия/адреса | FastEmbed `e5-large` + numpy | Нет |
| Chroma/RAG | Поиск по чанкам документов и ответы с цитатами | ChromaDB + `e5-large` + LLM | Только при включённом LLM |
| LLM-чат | Скрытый `/chat/` | DeepSeek/OpenRouter | Да, если задан ключ |
| Геокодирование | Адрес → координаты для карты | Nominatim/OpenStreetMap | Да, адрес уходит в OSM |

Важно: извлечение сроков — это **не LLM**, а детерминированные правила.
Это сделано специально: меньше галлюцинаций и не нужен ключ модели.

## Архитектура

```mermaid
flowchart LR
    PDF[PDF приказа] --> TL[Текстовый слой]
    TL -->|нет текста| OCR[Tesseract OCR]
    TL --> Rules[Правила извлечения]
    OCR --> Rules
    Rules --> Preview[Предпросмотр карточки]
    Preview --> Inspector[Инспектор]
    Inspector --> DB[(PostgreSQL)]

    PDF --> Chunks[Чанки по страницам]
    Chunks --> Embed[e5-large эмбеддинги]
    Embed --> Chroma[(ChromaDB)]
    Chroma --> Chat[RAG-чат /chat/ опционально]

    Address[Адрес объекта] --> Nominatim[Nominatim]
    Nominatim --> Coords[lat/lon]
    Coords --> Map[Карта]
```

Подробнее: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Стек

- Python 3.10+ (в Docker — 3.12);
- Django 5.2;
- PostgreSQL 18;
- ChromaDB 1.5;
- FastEmbed и модель `intfloat/multilingual-e5-large`;
- Tesseract OCR (`rus+eng`);
- pypdf;
- Docker и Docker Compose;
- gunicorn + WhiteNoise;
- pytest и ruff.

## Структура репозитория

```text
config/                 настройки Django
heritage/               приложение: модели, формы, views, сервисы
okn_core/               извлечение, чанкинг, эмбеддинги, Chroma, LLM
templates/              HTML-шаблоны
static/                 CSS и JS
scripts/                обслуживающие скрипты
tests/                  core-тесты
docs/                   архитектура, деплой, эксплуатация
manage.py
Dockerfile
docker-compose.yml
```

## Быстрый старт в Docker

Требования: Docker, Docker Compose, свободный порт 8000.

```bash
git clone https://github.com/lvalukvlad/okn-inspector.git
cd okn-inspector

cp .env.example .env
# отредактируйте .env: DJANGO_SECRET_KEY, DJANGO_ALLOWED_HOSTS

docker compose up -d --build
docker compose ps
curl http://127.0.0.1:8000/health
```

Ожидаемый ответ:

```json
{"status": "ok", "database": true}
```

Сайт: `http://127.0.0.1:8000/`.

Если на машине несколько Docker-контекстов и контейнеры запускаются в
`default`, используйте `DOCKER_CONTEXT=default docker compose ...`.

Остановить:

```bash
docker compose stop
```

`docker compose down -v` удаляет базу — не используйте без необходимости.

## Конфигурация

Все параметры — в `.env` (шаблон: `.env.example`).

| Переменная | Назначение |
|---|---|
| `DJANGO_SECRET_KEY` | секрет Django, обязателен в production |
| `DJANGO_DEBUG` | `0` в production |
| `DJANGO_ALLOWED_HOSTS` | домен и IP сервера |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | HTTPS- origin для форм |
| `DATABASE_URL` | PostgreSQL для локального запуска |
| `OKN_MATERIALS` | каталог с PDF и `corpus/` |
| `OKN_CORPUS` | каталог корпуса, если он вынесен отдельно |
| `OKN_CHROMA_HOST` | каталог Chroma на хосте для Docker |
| `OKN_FASTEMBED_HOST` | кэш модели на хосте для Docker |
| `EMBEDDING_MODEL` | модель эмбеддингов |
| `EMBEDDING_QUERY_PREFIX`, `EMBEDDING_PASSAGE_PREFIX` | префиксы e5 |
| `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY` | только для скрытого LLM-чата |

Паролей учётных записей в `.env` нет: пользователи хранятся в Django/PostgreSQL.

## Учётные записи

Самостоятельной регистрации нет. Учётные записи создаёт администратор:

- `owner` — superuser, доступ в `/admin/` и приложение;
- `customer` — инспектор, доступ в приложение без админки.

Создать администратора:

```bash
docker compose exec web python manage.py createsuperuser
```

Пользователь меняет свой логин и пароль на странице `/profile/`.
Пять неудачных попыток входа с одного IP блокируют вход на 15 минут.
Сессия живёт двое суток.

## Данные и хранилища

| Данные | Где лежат | В Git |
|---|---|---|
| Объекты, обязательства, пользователи | PostgreSQL, volume `okn_pg18` | Нет |
| Загруженные PDF | `data/uploads/` | Нет |
| Корпус PDF | `OKN_CORPUS` / `materials/corpus` | Нет |
| Векторный индекс | Chroma, `OKN_CHROMA_HOST` | Нет |
| Модель эмбеддингов | `OKN_FASTEMBED_HOST` / `.cache/fastembed` | Нет |
| Кэш поиска объектов | `.cache/object_search.npz` | Нет |

Корпус и модель в репозиторий не входят. Для переноса на сервер см.
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Индексация и поиск

### Поиск объектов по смыслу

Страница `/objects/`: при вводе запроса без сортировки используется локальная
модель. Если модель или кэш недоступны, поиск автоматически откатывается к
обычному поиску по подстроке.

Построить кэш:

```bash
docker compose exec web python manage.py index_object_search
```

Кэш `.cache/object_search.npz` в Docker не смонтирован отдельным volume:
после пересоздания контейнера команду нужно выполнить заново. Для переноса
готового файла используйте `docker cp`.

### Chroma и документы

Индексация документов в Chroma:

```bash
docker compose exec -d web sh -c \
  "nice -n 10 python manage.py index_corpus >> /app/data/uploads/index_corpus.log 2>&1"
```

Прогресс:

```bash
docker compose exec web tail -f /app/data/uploads/index_corpus.log
```

Особенности:

- PDF с текстовым слоем индексируются быстро;
- сканы распознаются Tesseract, это долго;
- уже проиндексированные документы пропускаются;
- `--limit N` ограничивает количество, `--rebuild` пересобирает индекс.

RAG-чат `/chat/` в меню не выведен. Для него нужен ключ DeepSeek/OpenRouter.
Отдельной страницы поиска по тексту приказов сейчас нет.

## Команды

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py index_object_search
python manage.py index_corpus --limit 20
python manage.py geocode_objects
python manage.py seed_demo
python manage.py ingest_document examples/sample_obligation.txt
python manage.py generate_summary --status in_progress
python manage.py ask "Какие требования по фасаду?"
```

`make test`, `make check`, `make index` — см. `Makefile`.

## Локальная разработка

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,rag]"

cp -n .env.example .env
./scripts/init_local_pg.sh
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 8001
```

Локальный PostgreSQL: `127.0.0.1:5433`, пользователь `okn`, пароль пустой.
Если Docker уже занимает 8000, используйте 8001.

## Тесты

```bash
python3 manage.py check
python3 -m pytest -q
python3 manage.py test heritage --noinput
uvx ruff check .
```

## Развёртывание на сервере

Кратко:

1. Ubuntu/Debian + Docker/Compose.
2. Клонировать репозиторий.
3. Настроить `.env`: секрет, домен, HTTPS-origin, пути к данным.
4. Перенести БД, корпус, uploads, Chroma и модель.
5. `docker compose up -d --build`.
6. Поставить Caddy/Nginx и HTTPS.
7. Создать пользователей и проверить `/health`.

Подробная инструкция: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

Рекомендуемый сервер: 4–8 vCPU, 8–16 ГБ RAM, 50+ ГБ диска.
Для полной OCR-индексации корпуса нужны CPU-ресурсы и время.

## Резервное копирование

Быстрый дамп:

```bash
docker compose exec -T db pg_dump -U okn -d okn -Fc \
  --no-owner --no-acl > okn_$(date +%F).dump
```

Восстановление и полный чеклист данных: [docs/OPERATIONS.md](docs/OPERATIONS.md).
Помните: дамп БД не содержит PDF корпуса, uploads, Chroma и модель.

## Безопасность

- не коммитьте `.env`, дампы БД и PDF;
- в production задайте сильный `DJANGO_SECRET_KEY`;
- включите HTTPS и secure-cookies;
- не открывайте PostgreSQL и порт 8000 наружу;
- смените временные пароли пользователей;
- регистрация закрыта, учётки создаёт администратор;
- для уязвимостей используйте GitHub Security Advisories.

Подробнее: [SECURITY.md](SECURITY.md).

## Ограничения

- OCR ошибается на плохих сканах, рукописных датах и сложных таблицах;
- пустые поля не заполняются догадками — их проверяет инспектор;
- геокодер ставит только дом или улицу, не центр города;
- полный корпус не проиндексирован: индексация может занимать дни;
- RAG-чат требует LLM-ключа и в демо не включён;
- система не является источником юридически значимых решений.

## Документация

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — архитектура и AI-контур;
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — развёртывание на сервере;
- [docs/OPERATIONS.md](docs/OPERATIONS.md) — эксплуатация, бэкапы, индексация;
- [SECURITY.md](SECURITY.md) — безопасность.

README оформлен по обычным практикам GitHub. Если заказчику нужны формальные
документы по ГОСТ 19/34 (описание программы, руководство оператора), их
оформляют отдельным комплектом.

## Лицензия

Proprietary. Все права защищены. См. [LICENSE](LICENSE).
