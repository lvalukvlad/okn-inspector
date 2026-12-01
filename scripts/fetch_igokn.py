#!/usr/bin/env python3
"""Скачать публичные приказы об охранных обязательствах с сайта ИГОКН.

PDF ложатся в materials/corpus/prikazy/{год}/, не в git-репозиторий.
Повторный запуск пропускает файлы, которые уже есть в манифесте.

    python scripts/fetch_igokn.py --years 2026
    python scripts/fetch_igokn.py --years 2016-2025
    python scripts/fetch_igokn.py --flash
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from html import unescape
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

BASE = "https://igokn.novreg.ru"
SECTION = (
    "/docs/inspektsiya_gosudarstvennoy_okhrany_kulturnogo_naslediya/"
    "igokn_prikazy_ob_utverzhdenii_okhrannogo_obyazatelstva/"
    "prikazy_ob_utverzhdenii_okhrannogo_obyazatelstva_{year}"
)
USER_AGENT = "OKN-inspector-corpus/1.0 (educational crawl of public orders)"
MATERIALS = Path(
    os.getenv("OKN_MATERIALS") or Path(__file__).resolve().parents[2] / "materials"
)
CORPUS = MATERIALS / "corpus"
MANIFEST = CORPUS / "manifest.csv"
COLUMNS = (
    "source",
    "year",
    "number",
    "date",
    "title",
    "archaeology",
    "url",
    "local_path",
    "bytes",
    "sha256",
)
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")


def iri(url: str) -> str:
    parts = urlsplit(url)
    path = quote(unquote(parts.path), safe="/%")
    query = quote(unquote(parts.query), safe="=&%")
    return urlunsplit((parts.scheme, parts.netloc, path, query, ""))


def fetch(url: str, *, timeout: int, data_dest: Path | None = None) -> bytes | None:
    request = urllib.request.Request(iri(url), headers={"User-Agent": USER_AGENT})
    delay = 2.0
    last_error: Exception | None = None
    for _ in range(4):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if data_dest is None:
                    return response.read()
                digest = hashlib.sha256()
                data_dest.parent.mkdir(parents=True, exist_ok=True)
                with data_dest.open("wb") as handle:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        handle.write(chunk)
                return digest.hexdigest().encode()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
            if data_dest is not None and data_dest.exists():
                data_dest.unlink()
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"не удалось скачать {url}: {last_error}")


def clean_text(raw: str) -> str:
    text = unescape(TAG_RE.sub(" ", raw))
    return SPACE_RE.sub(" ", text).strip()


def parse_items(html: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    parts = html.split('class="documents-page__item"')[1:]
    for part in parts:
        title_match = re.search(
            r'class="documents-page__item-title[\s\S]*?<div>([\s\S]*?)</div>',
            part,
        )
        href_match = re.search(r'href="(/upload/[^"]+\.pdf)"', part, re.I)
        if not title_match or not href_match:
            continue
        number_match = re.search(r"Номер:\s*([^<]+)", part)
        date_match = re.search(
            r'class="font-12 documents-page__item-date">\s*([^<]+)',
            part,
        )
        title = clean_text(title_match.group(1))
        items.append(
            {
                "title": title,
                "number": clean_text(number_match.group(1)) if number_match else "",
                "date": clean_text(date_match.group(1)) if date_match else "",
                "url": BASE + href_match.group(1),
                "archaeology": "yes" if "археолог" in title.casefold() else "no",
            }
        )
    return items


def page_count(html: str) -> int:
    numbers = [int(value) for value in re.findall(r"PAGEN_1=(\d+)", html)]
    return max(numbers) if numbers else 1


def safe_name(url: str, *, archaeology: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    name = name.replace("\x00", "").replace("/", "_").strip()
    name = SPACE_RE.sub(" ", name)
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    if archaeology == "yes" and not name.casefold().startswith("archaeology_"):
        name = "archaeology_" + name
    return name[:180]


def unique_path(directory: Path, filename: str, url: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    digest = hashlib.sha256(url.encode()).hexdigest()[:8]
    stem = candidate.stem[:150]
    return directory / f"{stem}_{digest}{candidate.suffix}"


def load_manifest() -> list[dict[str, str]]:
    if not MANIFEST.exists():
        return []
    with MANIFEST.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def save_manifest(rows: list[dict[str, str]]) -> None:
    CORPUS.mkdir(parents=True, exist_ok=True)
    temporary = MANIFEST.with_suffix(".csv.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in COLUMNS})
    temporary.replace(MANIFEST)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def free_mb(path: Path) -> int:
    return shutil.disk_usage(path).free // (1024 * 1024)


def collect_year(year: int, delay: float) -> list[dict[str, str]]:
    first = BASE + SECTION.format(year=year)
    html = fetch(first, timeout=40)
    assert isinstance(html, bytes)
    text = html.decode("utf-8", "replace")
    found = parse_items(text)
    total_pages = page_count(text)
    time.sleep(delay)
    for page in range(2, total_pages + 1):
        html = fetch(f"{first}?PAGEN_1={page}", timeout=40)
        assert isinstance(html, bytes)
        found.extend(parse_items(html.decode("utf-8", "replace")))
        time.sleep(delay)
    unique: dict[str, dict[str, str]] = {}
    for item in found:
        unique[item["url"]] = item
    print(f"{year}: страниц {total_pages}, pdf {len(unique)}", flush=True)
    return list(unique.values())


def download_years(years: list[int], delay: float, min_free_mb: int) -> None:
    rows = load_manifest()
    by_url = {row["url"]: row for row in rows if row.get("url")}
    stopped = False
    for year in years:
        items = collect_year(year, delay)
        directory = CORPUS / "prikazy" / str(year)
        for item in items:
            existing = by_url.get(item["url"])
            if existing:
                path = MATERIALS / existing["local_path"]
                if path.exists() and path.stat().st_size > 0:
                    continue
            if free_mb(CORPUS if CORPUS.exists() else MATERIALS) < min_free_mb:
                print(
                    f"Остановка: свободно меньше {min_free_mb} МБ. "
                    "Повторный запуск продолжит с этого места.",
                    flush=True,
                )
                stopped = True
                break
            filename = safe_name(item["url"], archaeology=item["archaeology"])
            destination = unique_path(directory, filename, item["url"])
            partial = destination.with_suffix(destination.suffix + ".part")
            digest_bytes = fetch(item["url"], timeout=120, data_dest=partial)
            assert digest_bytes is not None
            partial.replace(destination)
            relative = destination.relative_to(MATERIALS).as_posix()
            row = {
                "source": "site",
                "year": str(year),
                "number": item["number"],
                "date": item["date"],
                "title": item["title"],
                "archaeology": item["archaeology"],
                "url": item["url"],
                "local_path": relative,
                "bytes": str(destination.stat().st_size),
                "sha256": digest_bytes.decode(),
            }
            if existing:
                rows = [row if current.get("url") == item["url"] else current for current in rows]
            else:
                rows.append(row)
            by_url[item["url"]] = row
            save_manifest(rows)
            print(f"  {year} {item['number'] or '—'} {destination.name}", flush=True)
            time.sleep(delay)
        if stopped:
            break
    site_rows = [row for row in rows if row.get("source") == "site"]
    print(f"В манифесте с сайта: {len(site_rows)}", flush=True)


def add_flash() -> int:
    rows = load_manifest()
    known = {row["local_path"] for row in rows}
    added = 0
    for path in sorted(MATERIALS.glob("Охранное обязательство*.pdf")):
        relative = path.relative_to(MATERIALS).as_posix()
        if relative in known:
            continue
        title = path.stem
        rows.append(
            {
                "source": "flash",
                "year": "",
                "number": "",
                "date": "",
                "title": title,
                "archaeology": "yes" if "археолог" in title.casefold() else "no",
                "url": "",
                "local_path": relative,
                "bytes": str(path.stat().st_size),
                "sha256": sha256_file(path),
            }
        )
        added += 1
        print(f"flash {relative}", flush=True)
    save_manifest(rows)
    print(f"Сканов с флешки добавлено: {added}", flush=True)
    return added


def parse_years(value: str) -> list[int]:
    if "-" in value:
        start, end = value.split("-", 1)
        first, last = int(start), int(end)
        step = 1 if last >= first else -1
        return list(range(first, last + step, step))
    return [int(part) for part in value.split(",") if part]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--years", default="", help="2026 или 2016-2025 или 2024,2025")
    parser.add_argument("--flash", action="store_true", help="добавить 8 сканов с флешки")
    parser.add_argument("--delay", type=float, default=0.6)
    parser.add_argument("--min-free-mb", type=int, default=500)
    args = parser.parse_args()
    if not args.years and not args.flash:
        parser.error("укажите --years и/или --flash")
    if args.years:
        download_years(parse_years(args.years), args.delay, args.min_free_mb)
    if args.flash:
        add_flash()
    return 0


if __name__ == "__main__":
    sys.exit(main())
