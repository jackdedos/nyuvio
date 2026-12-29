#!/usr/bin/env python3
"""Generador de catálogos estáticos compatibles con Nuvio y Stremio (GitHub Pages)."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import io
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "listas.json"
DEFAULT_ENV = BASE_DIR / ".env"
DEFAULT_CACHE = BASE_DIR / ".tmdb_cache.json"
DEFAULT_DOCS = BASE_DIR / "docs"
DEFAULT_EXTRAS = BASE_DIR / "extras_trailers.json"

IMDB_RE = re.compile(r"^tt\d{6,}$", re.IGNORECASE)
LEADING_NUM_RE = re.compile(r"^\d+[\.\)\-]\s*")
TRAILING_YEAR_RE = re.compile(r"^(.*?)\s*\((\d{4})\)\s*$")


def load_env(env_path: Path) -> None:
    """Carga variables KEY=VALUE desde un archivo .env sin sobrescribir os.environ."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_year(value: Any) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"\b(18\d{2}|19\d{2}|20\d{2})\b", text)
    if match:
        return int(match.group(1))
    return None


def _extract_release_year(release_date: Optional[str]) -> Optional[int]:
    if not release_date:
        return None
    match = re.match(r"^(\d{4})", release_date.strip())
    return int(match.group(1)) if match else None


def _parse_imdb(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    if IMDB_RE.match(text):
        return text.lower()
    return None


def parse_csv_text(text: str) -> list[dict[str, Any]]:
    """Parsea un CSV simple o un CSV exportado de Letterboxd (list export v7)."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return []

    title_keys = {"name", "title", "titulo", "título"}
    year_keys = {"year", "año", "ano"}
    imdb_keys = {"imdbid", "imdb_id", "imdb"}
    note_keys = {"description", "nota", "note"}

    header_idx: Optional[int] = None
    col_map: dict[str, int] = {}

    def _build_col_map(normalized: list[str]) -> dict[str, int]:
        mapping: dict[str, int] = {}
        for col_i, cell in enumerate(normalized):
            if cell in title_keys and "title" not in mapping:
                mapping["title"] = col_i
            elif cell in year_keys and "year" not in mapping:
                mapping["year"] = col_i
            elif cell in imdb_keys and "imdb" not in mapping:
                mapping["imdb"] = col_i
            elif cell in note_keys and "note" not in mapping:
                mapping["note"] = col_i
        return mapping

    # En exportaciones de Letterboxd (v7) la fila de metadatos incluye Date,Name,Tags,URL,Description
    # antes de la tabla real Position,Name,Year,URL,Description. Preferimos la cabecera de la tabla.
    fallback_idx: Optional[int] = None
    fallback_map: dict[str, int] = {}
    for idx, row in enumerate(rows):
        normalized = [cell.strip().lower() for cell in row]
        if not any(cell in title_keys for cell in normalized):
            continue
        is_lb_meta = "date" in normalized and "tags" in normalized and "position" not in normalized
        has_movie_cols = any(
            cell in (year_keys | imdb_keys | {"position"}) for cell in normalized
        )
        mapping = _build_col_map(normalized)
        if has_movie_cols and not is_lb_meta:
            header_idx = idx
            col_map = mapping
            break
        if not is_lb_meta and fallback_idx is None:
            fallback_idx = idx
            fallback_map = mapping

    if header_idx is None and fallback_idx is not None:
        header_idx = fallback_idx
        col_map = fallback_map

    if header_idx is None:
        raise ValueError("No se encontró una fila de cabecera válida (Name/Title/Titulo/Título).")

    entries: list[dict[str, Any]] = []
    for row in rows[header_idx + 1 :]:
        if not row or not any(cell.strip() for cell in row):
            continue

        def get_col(name: str) -> str:
            i = col_map.get(name)
            if i is None or i >= len(row):
                return ""
            return row[i].strip()

        raw_title = get_col("title")
        year = _parse_year(get_col("year"))
        imdb_id = _parse_imdb(get_col("imdb"))
        note = get_col("note") or None

        if not raw_title and not imdb_id:
            continue

        if raw_title and year is None:
            year_match = TRAILING_YEAR_RE.match(raw_title)
            if year_match:
                raw_title = year_match.group(1).strip()
                year = int(year_match.group(2))

        entries.append(
            {
                "title": raw_title,
                "year": year,
                "imdb_id": imdb_id,
                "note": note,
            }
        )
    return entries


def parse_txt_text(text: str) -> list[dict[str, Any]]:
    """Parsea una lista .txt línea a línea."""
    entries: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        if "|" in line:
            parts = [part.strip() for part in line.split("|")]
            first = LEADING_NUM_RE.sub("", parts[0]).strip()
            year: Optional[int] = None
            imdb_id: Optional[str] = None
            note: Optional[str] = None
            title = ""

            if IMDB_RE.match(first):
                imdb_id = first.lower()
            else:
                title = first

            if len(parts) >= 2 and parts[1]:
                maybe_imdb = _parse_imdb(parts[1])
                if maybe_imdb and not imdb_id:
                    imdb_id = maybe_imdb
                else:
                    year = _parse_year(parts[1])

            if len(parts) >= 3 and parts[2]:
                maybe_imdb = _parse_imdb(parts[2])
                if maybe_imdb:
                    imdb_id = maybe_imdb
                else:
                    note = parts[2]

            if len(parts) >= 4 and parts[3]:
                extra_note = " | ".join(p for p in parts[3:] if p).strip()
                if extra_note:
                    note = f"{note}\n{extra_note}" if note else extra_note

            if title and year is None:
                year_match = TRAILING_YEAR_RE.match(title)
                if year_match:
                    title = year_match.group(1).strip()
                    year = int(year_match.group(2))

            if title or imdb_id:
                entries.append(
                    {
                        "title": title,
                        "year": year,
                        "imdb_id": imdb_id,
                        "note": note or None,
                    }
                )
            continue

        cleaned = LEADING_NUM_RE.sub("", line).strip()
        if IMDB_RE.match(cleaned):
            entries.append(
                {
                    "title": "",
                    "year": None,
                    "imdb_id": cleaned.lower(),
                    "note": None,
                }
            )
            continue

        year_match = TRAILING_YEAR_RE.match(cleaned)
        if year_match:
            title = year_match.group(1).strip()
            year = int(year_match.group(2))
        else:
            title = cleaned
            year = None

        if title:
            entries.append(
                {
                    "title": title,
                    "year": year,
                    "imdb_id": None,
                    "note": None,
                }
            )
    return entries


def parse_list_file(path: Path) -> list[dict[str, Any]]:
    """Lee y parsea un archivo de lista .csv o .txt."""
    text = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return parse_csv_text(text)
    if suffix == ".txt":
        return parse_txt_text(text)
    raise ValueError(f"Formato no soportado para '{path}': usa .txt o .csv.")


class TMDBClient:
    """Cliente minimalista de la API v3 de TMDB usando solo librería estándar."""

    BASE_URL = "https://api.themoviedb.org/3"

    def __init__(
        self,
        read_token: Optional[str] = None,
        api_key: Optional[str] = None,
        cache_path: Path = DEFAULT_CACHE,
        use_cache: bool = True,
    ) -> None:
        self.read_token = (read_token or "").strip() or None
        self.api_key = (api_key or "").strip() or None
        if not self.read_token and not self.api_key:
            raise ValueError(
                "Falta credencial de TMDB. Rellena TMDB_READ_TOKEN o TMDB_API_KEY en .env."
            )
        self.cache_path = cache_path
        self.use_cache = use_cache
        self._cache_lock = threading.Lock()
        self._cache_dirty = False
        self.cache: dict[str, Any] = {}
        if self.use_cache and self.cache_path.exists():
            try:
                loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.cache = loaded
            except Exception:
                self.cache = {}

    def save_cache(self, force: bool = False) -> None:
        with self._cache_lock:
            if not self._cache_dirty and not force:
                return
            self.cache_path.write_text(
                json.dumps(self.cache, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self._cache_dirty = False

    def _get(self, path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        query = dict(params or {})
        headers = {
            "Accept": "application/json",
            "User-Agent": "mi-nuvio-catalogos/1.0",
        }
        if self.read_token:
            headers["Authorization"] = f"Bearer {self.read_token}"
        elif self.api_key:
            query["api_key"] = self.api_key

        url = f"{self.BASE_URL}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"

        req = urllib.request.Request(url, headers=headers, method="GET")
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 2:
                    retry_after = exc.headers.get("Retry-After")
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else 1.5
                    time.sleep(delay)
                    continue
                body = exc.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"Error HTTP {exc.code} en TMDB ({path}): {body}") from exc
        raise RuntimeError(f"No se pudo completar la petición a TMDB ({path}).")

    def get_movie_details(self, tmdb_id: int, language: str = "es-ES") -> dict[str, Any]:
        data = self._get(
            f"/movie/{tmdb_id}",
            {"language": language, "append_to_response": "external_ids"},
        )
        imdb_id = data.get("imdb_id") or (data.get("external_ids") or {}).get("imdb_id")
        if imdb_id:
            imdb_id = str(imdb_id).strip().lower()
        poster_path = data.get("poster_path")
        backdrop_path = data.get("backdrop_path")
        poster = f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else None
        if not poster and imdb_id:
            poster = f"https://images.metahub.space/poster/medium/{imdb_id}/img"
        background = f"https://image.tmdb.org/t/p/w1280{backdrop_path}" if backdrop_path else None
        release_year = _extract_release_year(data.get("release_date"))
        genres = [g["name"] for g in (data.get("genres") or []) if g.get("name")]
        vote_avg = data.get("vote_average")

        return {
            "tmdb_id": data.get("id"),
            "imdb_id": imdb_id or None,
            "title": data.get("title") or data.get("original_title") or "",
            "original_title": data.get("original_title") or "",
            "overview": (data.get("overview") or "").strip(),
            "poster": poster,
            "background": background,
            "release_year": str(release_year) if release_year else None,
            "genres": genres,
            "vote_average": float(vote_avg) if vote_avg else 0.0,
            "runtime": data.get("runtime"),
        }

    def find_by_imdb(self, imdb_id: str, language: str = "es-ES") -> Optional[dict[str, Any]]:
        imdb_key = imdb_id.strip().lower()
        if self.use_cache:
            with self._cache_lock:
                if imdb_key in self.cache:
                    return self.cache[imdb_key]

        data = self._get(
            f"/find/{urllib.parse.quote(imdb_key)}",
            {"external_source": "imdb_id", "language": language},
        )
        results = data.get("movie_results") or []
        if not results:
            return None
        details = self.get_movie_details(int(results[0]["id"]), language=language)
        if not details.get("imdb_id"):
            details["imdb_id"] = imdb_key
        if self.use_cache:
            with self._cache_lock:
                self.cache[imdb_key] = details
                self._cache_dirty = True
        return details

    @staticmethod
    def _norm_title(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()

    @classmethod
    def _pick_best_candidate(
        cls,
        results: list[dict[str, Any]],
        title: str,
        target_year: Optional[int],
    ) -> Optional[dict[str, Any]]:
        if not results:
            return None
        norm_query = cls._norm_title(title)

        candidates: list[tuple[int, dict[str, Any]]] = []
        if target_year is not None:
            for item in results:
                rel_year = _extract_release_year(item.get("release_date"))
                if rel_year is not None and abs(rel_year - target_year) <= 2:
                    candidates.append((abs(rel_year - target_year), item))
            if not candidates:
                return None
        else:
            candidates = [(0, item) for item in results]

        def score(pair: tuple[int, dict[str, Any]]) -> tuple[int, int, int, float, float]:
            year_diff, item = pair
            item_title = cls._norm_title(item.get("title") or "")
            item_orig = cls._norm_title(item.get("original_title") or "")
            exact_title = 1 if norm_query and (item_title == norm_query or item_orig == norm_query) else 0
            # Penalizar levemente extras/making-of que contienen el título como subcadena sin coincidir exacto
            year_score = -year_diff
            votes = math.log1p(max(0, int(item.get("vote_count") or 0)))
            pop = math.log1p(max(0.0, float(item.get("popularity") or 0.0)))
            return (exact_title, year_score, 1 if item.get("poster_path") else 0, votes, pop)

        candidates.sort(key=score, reverse=True)
        return candidates[0][1]

    def search_movie(
        self, title: str, year: Optional[int] = None, language: str = "es-ES"
    ) -> Optional[dict[str, Any]]:
        cache_key = f"{title.strip().lower()}::{year or ''}"
        if self.use_cache:
            with self._cache_lock:
                if cache_key in self.cache:
                    return self.cache[cache_key]

        chosen: Optional[dict[str, Any]] = None
        if year is not None:
            data = self._get(
                "/search/movie",
                {"query": title, "year": str(year), "language": language},
            )
            results = data.get("results") or []
            chosen = self._pick_best_candidate(results, title, year)
            if not chosen:
                data_fallback = self._get(
                    "/search/movie",
                    {"query": title, "language": language},
                )
                fallback_results = data_fallback.get("results") or []
                chosen = self._pick_best_candidate(fallback_results, title, year)
        else:
            data = self._get(
                "/search/movie",
                {"query": title, "language": language},
            )
            results = data.get("results") or []
            chosen = self._pick_best_candidate(results, title, None)

        if not chosen:
            return None

        details = self.get_movie_details(int(chosen["id"]), language=language)
        if self.use_cache:
            with self._cache_lock:
                self.cache[cache_key] = details
                if details.get("imdb_id"):
                    self.cache[details["imdb_id"]] = details
                self._cache_dirty = True
        return details

    def get_movie_videos(self, tmdb_id: int, max_videos: int = 4) -> list[dict[str, Any]]:
        """Obtiene tráilers/clips oficiales de YouTube desde TMDB (es-ES y fallback en-US)."""
        cache_key = f"videos::{tmdb_id}"
        if self.use_cache:
            with self._cache_lock:
                if cache_key in self.cache:
                    return self.cache[cache_key]

        type_rank = {"Trailer": 0, "Teaser": 1, "Clip": 2}
        collected: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}

        for lang_idx, lang_code in enumerate(("es-ES", "en-US")):
            try:
                data = self._get(f"/movie/{tmdb_id}/videos", {"language": lang_code})
            except Exception:
                continue
            for item in data.get("results") or []:
                if str(item.get("site") or "") != "YouTube":
                    continue
                v_type = str(item.get("type") or "")
                if v_type not in type_rank:
                    continue
                yt_key = str(item.get("key") or "").strip()
                if not yt_key:
                    continue
                is_official = 0 if item.get("official") else 1
                rank = (lang_idx, is_official, type_rank[v_type])
                prev = collected.get(yt_key)
                if prev is None or rank < prev[0]:
                    short_lang = "es" if lang_code.startswith("es") else "en"
                    title = str(item.get("name") or "").strip() or v_type
                    collected[yt_key] = (
                        rank,
                        {
                            "ytId": yt_key,
                            "title": title,
                            "type": v_type,
                            "lang": short_lang,
                        },
                    )

        ordered = [v for _, v in sorted(collected.values(), key=lambda pair: pair[0])][:max_videos]
        if self.use_cache:
            with self._cache_lock:
                self.cache[cache_key] = ordered
                self._cache_dirty = True
        return ordered


def build_meta(details: dict[str, Any], note: Optional[str] = None) -> dict[str, Any]:
    """Construye el objeto meta compatible con el protocolo de catálogos de Stremio/Nuvio."""
    overview = (details.get("overview") or "").strip()
    if note and overview:
        description = f"{note.strip()}\n\n{overview}"
    elif note:
        description = note.strip()
    else:
        description = overview

    meta: dict[str, Any] = {
        "id": details["imdb_id"],
        "type": "movie",
        "name": details.get("title") or details.get("original_title") or details["imdb_id"],
        "posterShape": "poster",
    }
    if details.get("poster"):
        meta["poster"] = details["poster"]
    if details.get("background"):
        meta["background"] = details["background"]
    if details.get("release_year"):
        meta["releaseInfo"] = str(details["release_year"])
    if description:
        meta["description"] = description
    if details.get("genres"):
        meta["genres"] = details["genres"]
    vote_average = details.get("vote_average") or 0.0
    if vote_average > 0:
        meta["imdbRating"] = f"{vote_average:.1f}"
    return meta


def generate_all(
    config_path: Path = DEFAULT_CONFIG,
    docs_dir: Path = DEFAULT_DOCS,
    env_path: Path = DEFAULT_ENV,
    cache_path: Path = DEFAULT_CACHE,
    extras_path: Path = DEFAULT_EXTRAS,
    use_cache: bool = True,
) -> int:
    load_env(env_path)
    if not config_path.exists():
        print(f"Error: no existe el archivo de configuración '{config_path}'.", file=sys.stderr)
        return 1

    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    addon_cfg = config.get("addon") or {}
    catalogs_cfg = [
        cat for cat in (config.get("catalogs") or []) if cat.get("enabled", True)
    ]

    extras_trailers: dict[str, list[dict[str, Any]]] = {}
    if extras_path.exists():
        try:
            loaded_extras = json.loads(extras_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded_extras, dict):
                extras_trailers = {
                    str(k).strip().lower(): v
                    for k, v in loaded_extras.items()
                    if isinstance(v, list) and v
                }
        except Exception as exc:
            print(f"Aviso: no se pudo leer '{extras_path}': {exc}", file=sys.stderr)

    docs_dir.mkdir(parents=True, exist_ok=True)
    nojekyll = docs_dir / ".nojekyll"
    if not nojekyll.exists():
        nojekyll.write_text("", encoding="utf-8")

    manifest_catalogs = [
        {
            "type": "movie",
            "id": cat["id"],
            "name": cat["name"],
        }
        for cat in catalogs_cfg
    ]

    resources = ["catalog", "meta"] if extras_trailers else ["catalog"]

    manifest = {
        "id": addon_cfg.get("id", "com.jesus.minuvio.catalogos"),
        "version": addon_cfg.get("version", "1.0.0"),
        "name": addon_cfg.get("name", "Mis Listas de Cine"),
        "description": addon_cfg.get(
            "description",
            "Catálogos personales de libros de cine y listas de Letterboxd",
        ),
        "resources": resources,
        "types": ["movie"],
        "idPrefixes": ["tt"],
        "catalogs": manifest_catalogs,
    }

    manifest_path = docs_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    if not catalogs_cfg:
        print(f"Manifest generado en '{manifest_path}' (0 catálogos configurados).")
        return 0

    client = TMDBClient(
        read_token=os.environ.get("TMDB_READ_TOKEN"),
        api_key=os.environ.get("TMDB_API_KEY"),
        cache_path=cache_path,
        use_cache=use_cache,
    )

    out_movie_dir = docs_dir / "catalog" / "movie"
    out_movie_dir.mkdir(parents=True, exist_ok=True)

    had_issues = False
    base_meta_by_imdb: dict[str, dict[str, Any]] = {}
    for cat in catalogs_cfg:
        cat_id = cat["id"]
        cat_name = cat["name"]
        rel_file = cat["file"]
        list_path = Path(rel_file)
        if not list_path.is_absolute():
            list_path = config_path.parent / list_path

        entries = parse_list_file(list_path)
        metas: list[dict[str, Any]] = []
        failed: list[str] = []

        def _resolve_one(idx: int, entry: dict[str, Any]) -> tuple[int, Optional[dict[str, Any]], Optional[str]]:
            label = entry["title"] or entry["imdb_id"] or f"fila {idx}"
            if entry["year"]:
                label = f"{label} ({entry['year']})"
            try:
                if entry["imdb_id"]:
                    details = client.find_by_imdb(entry["imdb_id"])
                else:
                    details = client.search_movie(entry["title"], entry["year"])
            except Exception as exc:
                return idx, None, f"  - [{idx}] {label}: error TMDB ({exc})"
            if not details:
                return idx, None, f"  - [{idx}] {label}: no encontrada en TMDB"
            if not details.get("imdb_id"):
                return idx, None, f"  - [{idx}] {label}: encontrada ({details.get('title')}) pero sin ID de IMDb"
            return idx, build_meta(details, note=entry.get("note")), None

        resolved: list[tuple[int, Optional[dict[str, Any]], Optional[str]]] = [
            (0, None, None)
        ] * len(entries)
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
            futures = {
                executor.submit(_resolve_one, idx, entry): idx - 1
                for idx, entry in enumerate(entries, start=1)
            }
            for fut in concurrent.futures.as_completed(futures):
                pos = futures[fut]
                resolved[pos] = fut.result()

        for _, meta, err in resolved:
            if err:
                failed.append(err)
            elif meta is not None:
                metas.append(meta)
                mid = str(meta.get("id") or "").lower()
                if mid and mid not in base_meta_by_imdb:
                    base_meta_by_imdb[mid] = meta

        if client.use_cache:
            client.save_cache()

        out_file = out_movie_dir / f"{cat_id}.json"
        out_file.write_text(
            json.dumps({"metas": metas}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Catálogo '{cat_name}' ({cat_id}): {len(metas)}/{len(entries)} películas resueltas -> {out_file}")
        if failed:
            had_issues = True
            print("Incidencias:")
            for line in failed:
                print(line)

    if extras_trailers:
        out_meta_dir = docs_dir / "meta" / "movie"
        out_meta_dir.mkdir(parents=True, exist_ok=True)
        meta_count = 0

        def _fetch_tmdb_videos(imdb_id: str) -> tuple[str, list[dict[str, Any]]]:
            cached = client.cache.get(imdb_id)
            tmdb_id = cached.get("tmdb_id") if isinstance(cached, dict) else None
            if not tmdb_id:
                try:
                    found = client.find_by_imdb(imdb_id)
                    tmdb_id = found.get("tmdb_id") if found else None
                except Exception:
                    tmdb_id = None
            if not tmdb_id:
                return imdb_id, []
            try:
                return imdb_id, client.get_movie_videos(int(tmdb_id), max_videos=4)
            except Exception:
                return imdb_id, []

        tmdb_videos_by_imdb: dict[str, list[dict[str, Any]]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            for idx_vid, (imdb_id, vids) in enumerate(
                executor.map(_fetch_tmdb_videos, extras_trailers.keys()), start=1
            ):
                tmdb_videos_by_imdb[imdb_id] = vids
                if idx_vid % 100 == 0 and client.use_cache:
                    client.save_cache()
        if client.use_cache:
            client.save_cache()

        for meta_idx, (imdb_id, items) in enumerate(extras_trailers.items(), start=1):
            base = dict(base_meta_by_imdb.get(imdb_id) or {})
            if not base:
                try:
                    details = client.find_by_imdb(imdb_id)
                except Exception as exc:
                    print(f"Aviso meta ({imdb_id}): error TMDB ({exc})")
                    continue
                if details:
                    base = build_meta(details)
                else:
                    base = {"id": imdb_id, "type": "movie", "name": imdb_id}
            base["imdb_id"] = imdb_id

            combined_items = list(items)
            seen_yt = {
                str(entry.get("ytId") or "").strip()
                for entry in combined_items
                if entry.get("ytId")
            }
            for tv in tmdb_videos_by_imdb.get(imdb_id) or []:
                tv_id = str(tv.get("ytId") or "").strip()
                if tv_id and tv_id not in seen_yt:
                    seen_yt.add(tv_id)
                    combined_items.append(tv)

            trailers: list[dict[str, Any]] = []
            trailer_streams: list[dict[str, Any]] = []
            for entry in combined_items:
                yt_id = str(entry.get("ytId") or "").strip()
                url = str(entry.get("url") or "").strip()
                title = str(entry.get("title") or "").strip() or None
                desc = str(entry.get("description") or "").strip() or None
                t_type = str(entry.get("type") or "Tertulia").strip()
                lang = str(entry.get("lang") or "es").strip()
                if yt_id:
                    t_obj: dict[str, Any] = {
                        "source": yt_id,
                        "type": t_type,
                        "lang": lang,
                    }
                    s_obj: dict[str, Any] = {"ytId": yt_id}
                    if title:
                        t_obj["name"] = title
                        s_obj["title"] = title
                    if desc and desc != title:
                        t_obj["description"] = desc
                        s_obj["description"] = desc
                    trailers.append(t_obj)
                    trailer_streams.append(s_obj)
                elif url:
                    t_obj = {"type": t_type, "url": url, "lang": lang}
                    s_obj = {"url": url}
                    if title:
                        t_obj["name"] = title
                        s_obj["title"] = title
                    if desc and desc != title:
                        t_obj["description"] = desc
                        s_obj["description"] = desc
                    trailers.append(t_obj)
                    trailer_streams.append(s_obj)

            if not trailers:
                continue
            base["trailers"] = trailers
            base["trailerStreams"] = trailer_streams
            meta_file = out_meta_dir / f"{imdb_id}.json"
            meta_file.write_text(
                json.dumps({"meta": base}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            meta_count += 1
            if meta_idx % 100 == 0 and client.use_cache:
                client.save_cache()
        print(f"Fichas meta con tráilers/tertulias generadas: {meta_count} -> {out_meta_dir}")

    if client.use_cache:
        client.save_cache()

    if had_issues:
        print("\nAviso: algunas películas no pudieron resolverse o carecen de ID de IMDb.")
    else:
        print("\nTodo generado correctamente.")
    return 0


def run_self_test() -> int:
    """Prueba en memoria los parsers .txt, CSV simple y Letterboxd export v7."""
    txt_sample = """
    # Comentario que se debe ignorar

    1. El Padrino (1972)
    2) Casablanca (1942)
    3- Blade Runner | 1982
    2001: Una odisea del espacio | 1968 | tt0062622 | Nota del libro
    tt0133093
    """
    txt_entries = parse_txt_text(txt_sample)
    assert len(txt_entries) == 5, f"TXT esperado 5, obtenido {len(txt_entries)}"
    assert txt_entries[0] == {"title": "El Padrino", "year": 1972, "imdb_id": None, "note": None}
    assert txt_entries[1] == {"title": "Casablanca", "year": 1942, "imdb_id": None, "note": None}
    assert txt_entries[2] == {"title": "Blade Runner", "year": 1982, "imdb_id": None, "note": None}
    assert txt_entries[3] == {
        "title": "2001: Una odisea del espacio",
        "year": 1968,
        "imdb_id": "tt0062622",
        "note": "Nota del libro",
    }
    assert txt_entries[4] == {"title": "", "year": None, "imdb_id": "tt0133093", "note": None}

    simple_csv = "\n".join(
        [
            "Title,Year,IMDB,Nota",
            "Origen,2010,tt1375666,Imprescindible",
            "Parasite,2019,,Ganadora del Oscar",
        ]
    )
    simple_entries = parse_csv_text(simple_csv)
    assert len(simple_entries) == 2
    assert simple_entries[0] == {
        "title": "Origen",
        "year": 2010,
        "imdb_id": "tt1375666",
        "note": "Imprescindible",
    }
    assert simple_entries[1] == {
        "title": "Parasite",
        "year": 2019,
        "imdb_id": None,
        "note": "Ganadora del Oscar",
    }

    letterboxd_csv = "\n".join(
        [
            "Letterboxd list export v7",
            "Date,Name,Tags,URL,Description",
            "2026-12-28,Una película para cada año de tu vida,,https://letterboxd.com/ejemplo/lista/,Del libro",
            "",
            "Position,Name,Year,URL,Description",
            "1,City Lights,1931,https://boxd.it/abc,Clásico mudo",
            "2,Vertigo,1958,https://boxd.it/def,",
        ]
    )
    lb_entries = parse_csv_text(letterboxd_csv)
    assert len(lb_entries) == 2
    assert lb_entries[0] == {
        "title": "City Lights",
        "year": 1931,
        "imdb_id": None,
        "note": "Clásico mudo",
    }
    assert lb_entries[1] == {
        "title": "Vertigo",
        "year": 1958,
        "imdb_id": None,
        "note": None,
    }

    print("OK: self-test de parsers (.txt, CSV simple, Letterboxd v7) superado.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Genera manifest.json y catálogos estáticos para Nuvio/Stremio."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="Ruta a listas.json")
    parser.add_argument("--docs", type=Path, default=DEFAULT_DOCS, help="Carpeta de salida (docs/)")
    parser.add_argument("--env", type=Path, default=DEFAULT_ENV, help="Ruta al archivo .env")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE, help="Ruta al archivo de caché")
    parser.add_argument("--extras", type=Path, default=DEFAULT_EXTRAS, help="Ruta a extras_trailers.json")
    parser.add_argument("--no-cache", action="store_true", help="Ignora la caché local de TMDB")
    parser.add_argument("--self-test", action="store_true", help="Ejecuta pruebas locales del parser")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    return generate_all(
        config_path=args.config,
        docs_dir=args.docs,
        env_path=args.env,
        cache_path=args.cache,
        extras_path=args.extras,
        use_cache=not args.no_cache,
    )


if __name__ == "__main__":
    raise SystemExit(main())
