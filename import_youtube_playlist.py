#!/usr/bin/env python3
"""Importa una playlist pública/oculta de YouTube y cruza sus vídeos con los catálogos de Ñuvio."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import unicodedata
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
DEFAULT_DOCS = BASE_DIR / "docs"
DEFAULT_CACHE = BASE_DIR / ".tmdb_cache.json"
DEFAULT_OUT = BASE_DIR / "extras_trailers.json"

PART_RE = re.compile(r"(?:\(\s*parte\s*(\d+)\s*\)|\bparte\s*(\d+)\b|\bpt\.?\s*(\d+)\b)", re.IGNORECASE)
PREFIX_RE = re.compile(
    r"^(?:¡?\s*qu[eé]\s+grande\s+es\s+el\s+cine\s*!?\s*(?:#\s*\d+\s*[-–—:|]|\s*[-–—:|])?\s*|qgeec\s*(?:#\s*\d+\s*[-–—:|]|\s*[-–—:|])?\s*)",
    re.IGNORECASE,
)
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
PAREN_RE = re.compile(r"\([^)]*\)")
BRACKET_RE = re.compile(r"\[[^\]]*\]")

STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas",
    "de", "del", "al", "en", "con", "por", "para", "sin",
    "y", "o", "a", "the", "of", "in", "on", "to", "for", "and",
}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def extract_playlist_id(url_or_id: str) -> str:
    raw = url_or_id.strip()
    if "list=" in raw:
        parsed = urllib.parse.urlparse(raw)
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("list"):
            return qs["list"][0]
    return raw


def _collect_videos_and_tokens(obj: Any, videos: list[tuple[str, str]], tokens: list[str]) -> None:
    if isinstance(obj, dict):
        if "lockupViewModel" in obj and isinstance(obj["lockupViewModel"], dict):
            lm = obj["lockupViewModel"]
            vid = lm.get("contentId")
            title = (
                lm.get("metadata", {})
                .get("lockupMetadataViewModel", {})
                .get("title", {})
                .get("content", "")
            )
            if isinstance(vid, str) and len(vid) == 11 and title:
                videos.append((vid, title.strip()))
        if "playlistVideoRenderer" in obj and isinstance(obj["playlistVideoRenderer"], dict):
            r = obj["playlistVideoRenderer"]
            vid = r.get("videoId")
            runs = r.get("title", {}).get("runs") or []
            title = "".join(x.get("text", "") for x in runs).strip() or (
                r.get("title", {}).get("simpleText", "").strip()
            )
            if isinstance(vid, str) and len(vid) == 11 and title:
                videos.append((vid, title))
        if "continuationCommand" in obj and isinstance(obj["continuationCommand"], dict):
            token = obj["continuationCommand"].get("token")
            if isinstance(token, str) and token:
                tokens.append(token)
        if "continuationEndpoint" in obj and isinstance(obj["continuationEndpoint"], dict):
            cc = obj["continuationEndpoint"].get("continuationCommand")
            if isinstance(cc, dict) and isinstance(cc.get("token"), str) and cc["token"]:
                tokens.append(cc["token"])
        for val in obj.values():
            _collect_videos_and_tokens(val, videos, tokens)
    elif isinstance(obj, list):
        for item in obj:
            _collect_videos_and_tokens(item, videos, tokens)


def _extract_continuation_from_list_section(contents_obj: Any) -> list[str]:
    tokens: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "continuationItemRenderer" in node:
                cir = node["continuationItemRenderer"]
                _collect_videos_and_tokens(cir, [], tokens)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(contents_obj)
    return tokens


def fetch_playlist_videos(playlist_id: str) -> list[tuple[str, str]]:
    url = f"https://www.youtube.com/playlist?list={urllib.parse.quote(playlist_id)}"
    html_bytes = subprocess.check_output(
        ["curl.exe", "-sSL", "-H", "Accept-Language: es-ES,es;q=0.9", url]
    )
    html_text = html_bytes.decode("utf-8", errors="replace")

    data_match = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", html_text, re.S)
    if not data_match:
        raise RuntimeError("No se encontró ytInitialData en la página de la playlist de YouTube.")
    data = json.loads(data_match.group(1))

    api_key_match = re.search(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"', html_text)
    api_key = api_key_match.group(1) if api_key_match else None

    videos_raw: list[tuple[str, str]] = []
    _collect_videos_and_tokens(data.get("contents", {}), videos_raw, [])
    seen_ids: set[str] = set()
    videos: list[tuple[str, str]] = []
    for vid, title in videos_raw:
        if vid not in seen_ids:
            seen_ids.add(vid)
            videos.append((vid, title))

    seen_tokens: set[str] = set()
    pending_tokens = _extract_continuation_from_list_section(data.get("contents", {}))
    if not pending_tokens:
        # fallback: buscar en tabSelected
        _collect_videos_and_tokens(data.get("contents", {}), [], pending_tokens)

    # Limitar a continuaciones válidas de carga de ítems (no chips/filtros)
    while api_key and pending_tokens:
        token = pending_tokens.pop(0)
        if token in seen_tokens:
            continue
        seen_tokens.add(token)

        payload = json.dumps(
            {
                "context": {
                    "client": {
                        "clientName": "WEB",
                        "clientVersion": "2.20250101.00.00",
                        "hl": "es",
                        "gl": "ES",
                    }
                },
                "continuation": token,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"https://www.youtube.com/youtubei/v1/browse?key={urllib.parse.quote(api_key)}",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept-Language": "es-ES,es;q=0.9",
                "User-Agent": "Mozilla/5.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                chunk = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            continue

        batch: list[tuple[str, str]] = []
        _collect_videos_and_tokens(chunk, batch, [])
        added = 0
        for vid, title in batch:
            if vid not in seen_ids:
                seen_ids.add(vid)
                videos.append((vid, title))
                added += 1
        if added > 0:
            next_tokens = _extract_continuation_from_list_section(chunk)
            if not next_tokens:
                _collect_videos_and_tokens(chunk, [], next_tokens)
            for nt in next_tokens:
                if nt not in seen_tokens and nt not in pending_tokens:
                    pending_tokens.append(nt)

    return videos


def load_catalog_movies(
    config_path: Path, docs_dir: Path, cache_path: Path, target_catalog: Optional[str]
) -> list[dict[str, Any]]:
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    cache: dict[str, Any] = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    movies: list[dict[str, Any]] = []
    seen_imdb: set[str] = set()

    catalogs = config.get("catalogs") or []
    ordered_cats = []
    if target_catalog:
        ordered_cats.extend([c for c in catalogs if c.get("id") == target_catalog])
    ordered_cats.extend([c for c in catalogs if c.get("id") != target_catalog])

    for cat in ordered_cats:
        cat_id = cat["id"]
        in_target = target_catalog is None or cat_id == target_catalog
        json_path = docs_dir / "catalog" / "movie" / f"{cat_id}.json"
        if not json_path.exists():
            continue
        metas = json.loads(json_path.read_text(encoding="utf-8")).get("metas") or []

        src_titles: list[str] = []
        src_path = Path(cat["file"])
        if not src_path.is_absolute():
            src_path = config_path.parent / src_path
        if src_path.exists() and src_path.suffix.lower() == ".txt":
            for raw_line in src_path.read_text(encoding="utf-8-sig").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                src_titles.append(line.split("|", 1)[0].strip())

        for idx, meta in enumerate(metas):
            imdb_id = str(meta.get("id") or "").lower()
            if not imdb_id or imdb_id in seen_imdb:
                continue
            seen_imdb.add(imdb_id)
            name = str(meta.get("name") or "").strip()
            year = str(meta.get("releaseInfo") or "").strip()
            orig = str((cache.get(imdb_id) or {}).get("original_title") or "").strip()
            aliases: list[str] = []
            for cand in (name, orig, src_titles[idx] if idx < len(src_titles) else ""):
                if cand:
                    n = norm(cand)
                    if n and n not in aliases:
                        aliases.append(n)
            movies.append(
                {
                    "imdb_id": imdb_id,
                    "name": name,
                    "year": int(year) if year.isdigit() else None,
                    "aliases": aliases,
                    "in_target": in_target,
                }
            )
    return movies


def extract_part_number(title: str) -> Optional[int]:
    m = PART_RE.search(title)
    if not m:
        return None
    for g in m.groups():
        if g:
            return int(g)
    return None


def clean_video_title_body(title: str) -> str:
    body = PREFIX_RE.sub("", title.strip()).strip()
    body = PART_RE.sub("", body)
    body = BRACKET_RE.sub("", body)
    body = PAREN_RE.sub("", body)
    body = re.sub(r"\s*[-–—:|]+\s*$", "", body)
    body = re.sub(r"^\s*[-–—:|]+\s*", "", body)
    body = re.sub(r"\s+", " ", body).strip()
    return body


def match_video_to_movies(
    video_title: str,
    movies: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    body = clean_video_title_body(video_title)
    norm_body = norm(body)
    if not norm_body:
        return []
    years = [int(y) for y in YEAR_RE.findall(video_title)]

    # Permitir títulos dobles separados por coma o " / "
    segments = [norm(seg) for seg in re.split(r"\s*(?:/|,|\by\b)\s*", body) if norm(seg)]
    all_keys = [norm_body] + [s for s in segments if s != norm_body and len(s) >= 4]

    exact_matches: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}
    for seg in all_keys:
        for mv in movies:
            if seg in mv["aliases"]:
                year_hit = 1 if (mv["year"] and mv["year"] in years) else 0
                target_hit = 1 if mv["in_target"] else 0
                score = (target_hit, year_hit, len(seg))
                prev = exact_matches.get(mv["imdb_id"])
                if prev is None or score > prev[0]:
                    exact_matches[mv["imdb_id"]] = (score, mv)

    if exact_matches:
        # Si hay empate de mismo segmento/título y varios candidatos, preferir target+año exacto
        matched = [v[1] for v in sorted(exact_matches.values(), key=lambda x: x[0], reverse=True)]
        # Deduplicar si el mismo segmento empató entre 2 pelis distintas (ej. remake): elegir mejor año/target
        if len(all_keys) == 1 and len(matched) > 1:
            return [matched[0]]
        # Si un título coincide con todo el cuerpo completo, quedarse con ese
        full_hits = [m for m in matched if norm_body in m["aliases"]]
        if full_hits:
            return [full_hits[0]]
        return matched

    # Segundo pase: contención exacta de alias completo (mínimo 6 caracteres y borde de palabra)
    padded_body = f" {norm_body} "
    best_by_alias: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
    for mv in movies:
        for alias in mv["aliases"]:
            if len(alias) < 6:
                continue
            if f" {alias} " in padded_body:
                year_hit = 1 if (mv["year"] and mv["year"] in years) else 0
                target_hit = 1 if mv["in_target"] else 0
                # Solo aceptar si está en target o coincide el año
                if not target_hit and not year_hit:
                    continue
                best_by_alias.append(((target_hit, year_hit, len(alias)), mv))
                break

    if best_by_alias:
        best_by_alias.sort(key=lambda x: x[0], reverse=True)
        # Permitir múltiples solo si sus alias no se solapan
        chosen: list[dict[str, Any]] = []
        used_aliases: list[str] = []
        for (_, _, _), mv in best_by_alias:
            hit_alias = next((a for a in mv["aliases"] if len(a) >= 6 and f" {a} " in padded_body), "")
            if any(hit_alias in ua or ua in hit_alias for ua in used_aliases):
                continue
            used_aliases.append(hit_alias)
            chosen.append(mv)
        return chosen

    return []


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Lee una playlist de YouTube y cruza sus vídeos con los catálogos de Ñuvio."
    )
    parser.add_argument("playlist", help="URL o ID de la playlist de YouTube")
    parser.add_argument("--catalog", default="", help="ID de catálogo prioritario (ej. garci-que-grande-es-el-cine)")
    parser.add_argument("--label", default="¡Qué grande es el cine!", help="Nombre de programa/etiqueta para las tarjetas")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--docs", type=Path, default=DEFAULT_DOCS)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    playlist_id = extract_playlist_id(args.playlist)
    videos = fetch_playlist_videos(playlist_id)
    print(f"Vídeos leídos de la playlist ({playlist_id}): {len(videos)}")

    target_cat = args.catalog.strip() or None
    movies = load_catalog_movies(args.config, args.docs, args.cache, target_cat)

    extras: dict[str, list[dict[str, Any]]] = {}
    if args.output.exists():
        try:
            loaded = json.loads(args.output.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                extras = loaded
        except Exception:
            extras = {}

    matched_videos = 0
    unmatched: list[tuple[str, str]] = []
    part_map: dict[str, list[tuple[int, dict[str, Any]]]] = {}

    for vid, vtitle in videos:
        hits = match_video_to_movies(vtitle, movies)
        if not hits:
            unmatched.append((vid, vtitle))
            continue
        matched_videos += 1
        part_num = extract_part_number(vtitle)
        for mv in hits:
            imdb_id = mv["imdb_id"]
            label_title = f"{args.label} — {mv['name']}"
            if part_num is not None:
                label_title = f"{label_title} (Parte {part_num})"
            item = {
                "ytId": vid,
                "title": label_title,
                "description": vtitle,
                "type": "Tertulia",
                "lang": "es",
            }
            part_map.setdefault(imdb_id, []).append((part_num if part_num is not None else 0, item))

    # Fusionar respetando orden de partes y evitando ytId duplicados
    for imdb_id, entries in part_map.items():
        entries.sort(key=lambda pair: pair[0])
        existing = extras.get(imdb_id) or []
        seen_yt = {e.get("ytId") for e in existing if e.get("ytId")}
        for _, item in entries:
            if item["ytId"] not in seen_yt:
                seen_yt.add(item["ytId"])
                existing.append(item)
        extras[imdb_id] = existing

    args.output.write_text(
        json.dumps(extras, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(f"Vídeos emparejados: {matched_videos}/{len(videos)}")
    print(f"Películas únicas con vídeo en '{args.output}': {len(extras)}")
    if unmatched:
        print(f"\nNo emparejados ({len(unmatched)}):")
        for vid, vtitle in unmatched:
            print(f"  - {vid} | {vtitle}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
