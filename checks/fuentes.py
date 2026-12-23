#!/usr/bin/env python3
"""Проверка источников карточек (протокол от 17.12.2026).

Для каждой опубликованной карточки из content/empresas/*.json:
  • ссылка открывается и не уводит на другой домен;
  • у прямой ссылки на странице или в PDF есть «ключи» (поле claves: цифры и названия, которые мы цитируем);
  • у реестра с формой поиска есть запрос, дата и файл скриншота;
  • архивная копия записана как web.archive.org/web/…

Запуск из корня сайта:  python3 checks/fuentes.py [slug …]     Код выхода 1 = есть ошибки (FALLO).
AVISO — проверить руками в браузере: сайт не отдаёт текст роботу (403, страница на JavaScript).
"""
from __future__ import annotations

import io
import logging
import json
import re
import ssl
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
logging.getLogger("pypdf").setLevel(logging.ERROR)
BUSCADORES = ("webapps.condusef.gob.mx", "rpca.profeco.gob.mx", "registros.condusef.gob.mx")


def dominio(host: str) -> str:
    parts = host.lower().split(".")
    return ".".join(parts[-3:] if len(parts) >= 3 and parts[-2] in ("com", "gob", "org") else parts[-2:])


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", t).lower()


def fetch(url: str) -> tuple[int, str, str, str]:
    """(status, final url, content type, text)"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "es-MX,es;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=40, context=ssl.create_default_context()) as r:
            body, ctype = r.read(12_000_000), r.headers.get("Content-Type", "")
            status, final = r.status, r.geturl()
    except urllib.error.HTTPError as ex:
        return ex.code, url, "", ""
    except Exception as ex:  # noqa: BLE001
        return 0, url, "", f"{type(ex).__name__}: {ex}"
    if "pdf" in ctype.lower() or body[:5] == b"%PDF-":
        try:
            from pypdf import PdfReader
            text = " ".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(body)).pages)
        except Exception as ex:  # noqa: BLE001
            text = f"(PDF no leído: {ex})"
        return status, final, "pdf", text
    html = body.decode("utf-8", "replace")
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)
    return status, final, "html", re.sub(r"<[^>]+>", " ", text) + " " + html  # keys may sit in JSON inside the page


def main() -> int:
    only = set(sys.argv[1:])
    fallos = avisos = ok = 0
    for f in sorted((ROOT / "content" / "empresas").glob("*.json")):
        o = json.loads(f.read_text(encoding="utf-8"))
        if not o.get("publicar") or o.get("pagina") or (only and o["slug"] not in only):
            continue
        for x in o.get("fuentes") or []:
            url = str(x.get("url") or "")
            if not url:
                continue
            u = urllib.parse.urlparse(url)
            tipo = str(x.get("tipo") or "").lower()
            buscador = tipo == "buscador" or (tipo != "directa" and u.netloc.lower() in BUSCADORES and not u.query)
            notes, level = [], "OK"
            if x.get("archivo") and not str(x["archivo"]).startswith("https://web.archive.org/web/"):
                notes.append("архивная копия — не web.archive.org/web/…"); level = "FALLO"
            if buscador:
                caps = [c for c in (x.get("capturas") or []) if c.get("src")]
                if not (x.get("consulta") and x.get("fecha") and caps):
                    notes.append("реестр без запроса, даты или скриншота"); level = "FALLO"
                for c in caps:
                    if not (ROOT / "public" / str(c["src"]).lstrip("/")).is_file():
                        notes.append(f"нет файла {c['src']}"); level = "FALLO"
            status, final, kind, text = fetch(url)
            if status == 0 and x.get("manual"):
                notes.append("сервер не отвечает роботу (поле manual) — проверено в браузере, перепроверять руками")
                level = "AVISO" if level == "OK" else level
            elif status == 0:
                notes.append(f"не открывается ({text[:80]})"); level = "FALLO"
            elif status in (404, 410) or status >= 500:
                notes.append(f"HTTP {status}"); level = "FALLO"
            elif status in (401, 403, 429):
                notes.append(f"HTTP {status}: сайт не пускает робота — проверить в браузере")
                level = "AVISO" if level == "OK" else level
            else:
                if dominio(urllib.parse.urlparse(final).netloc) != dominio(u.netloc):
                    notes.append(f"уводит на другой домен: {final[:70]}"); level = "FALLO"
                faltan = [k for k in (x.get("claves") or []) if norm(str(k)) not in norm(text)]
                if faltan and not buscador:
                    notes.append("в тексте страницы нет: " + ", ".join(map(str, faltan)) + " — проверить в браузере (страница может строиться скриптом)")
                    level = "AVISO" if level == "OK" else level
                if not buscador and not x.get("claves"):
                    notes.append("нет ключей (claves) для сверки")
                    level = "AVISO" if level == "OK" else level
            if not buscador and not x.get("archivo"):
                notes.append("нет архивной копии")
                level = "AVISO" if level == "OK" else level
            fallos += level == "FALLO"; avisos += level == "AVISO"; ok += level == "OK"
            print(f"{level:5} {o['slug']:14} {url[:72]}" + ("\n        " + "; ".join(notes) if notes else ""))
    print(f"\nИсточников: {ok + avisos + fallos} · OK {ok} · AVISO {avisos} · FALLO {fallos}")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
