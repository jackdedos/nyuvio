#!/usr/bin/env python3
"""Importa cualquier lista pública de Letterboxd a un archivo .txt para build_catalogs.py."""

from __future__ import annotations

import argparse
import html
import re
import subprocess
import sys
from pathlib import Path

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

POSTER_LIST_RE = re.compile(r'<ul[^>]*class="[^"]*\bposter-list\b[^"]*"[^>]*>(.*?)</ul>', re.S)
ITEM_RE = re.compile(r'data-item-name="([^"]+)"')
TRAILING_YEAR_RE = re.compile(r"^(.*?)\s*\((\d{4})\)\s*$")


def resolve_list_url(raw_url: str) -> str:
    """Resuelve redirecciones (p. ej. enlaces cortos boxd.it/...) y devuelve la URL base con barra final."""
    proc = subprocess.run(
        ["curl.exe", "-sS", "-L", "-I", raw_url],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    final_url = raw_url
    for line in proc.stdout.splitlines():
        if line.lower().startswith("location:"):
            candidate = line.split(":", 1)[1].strip()
            if candidate.startswith("http"):
                final_url = candidate
    final_url = final_url.split("?", 1)[0].split("#", 1)[0]
    final_url = re.sub(r"/page/\d+/?$", "/", final_url)
    if not final_url.endswith("/"):
        final_url += "/"
    return final_url


def fetch_page(url: str) -> str:
    proc = subprocess.run(
        ["curl.exe", "-sSL", url],
        capture_output=True,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace")


def extract_movies(base_url: str) -> list[tuple[str, str]]:
    """Recorre todas las páginas de la lista y devuelve [(titulo, año), ...] en orden exacto."""
    movies: list[tuple[str, str]] = []
    page = 1
    while True:
        page_url = base_url if page == 1 else f"{base_url}page/{page}/"
        body = fetch_page(page_url)
        list_match = POSTER_LIST_RE.search(body)
        chunk = list_match.group(1) if list_match else body
        raw_items = [html.unescape(item).strip() for item in ITEM_RE.findall(chunk)]
        if not raw_items:
            break
        for item in raw_items:
            match = TRAILING_YEAR_RE.match(item)
            if match:
                movies.append((match.group(1).strip(), match.group(2)))
            else:
                movies.append((item, ""))
        if len(raw_items) < 100:
            break
        page += 1
    return movies


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Importa una lista pública de Letterboxd a formato .txt compatible con Ñuvio."
    )
    parser.add_argument("url", help="URL de la lista de Letterboxd (o enlace corto boxd.it/...)")
    parser.add_argument("output", type=Path, help="Archivo .txt de salida")
    parser.add_argument("--header", default="", help="Comentario opcional para la primera línea")
    parser.add_argument("--sort-year", action="store_true", help="Ordena cronológicamente por año ascendente")
    parser.add_argument("--reverse", action="store_true", help="Invierte el orden de las películas")
    args = parser.parse_args()

    base_url = resolve_list_url(args.url.strip())
    movies = extract_movies(base_url)
    if not movies:
        print(f"Error: no se encontraron películas en '{base_url}'.", file=sys.stderr)
        return 1
    if args.sort_year:
        movies.sort(key=lambda item: int(item[1]) if item[1].isdigit() else 9999)
    if args.reverse:
        movies.reverse()

    lines: list[str] = []
    if args.header.strip():
        lines.append(f"# {args.header.strip()}")
    for title, year in movies:
        if year:
            lines.append(f"{title} | {year}")
        else:
            lines.append(title)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Importadas {len(movies)} películas desde {base_url} -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
