#!/usr/bin/env python3
"""Внутренние ссылки и якоря собранного сайта (папка public/), без сети.

Проверяет на каждой странице: ведёт ли каждая внутренняя ссылка на существующую страницу или файл
и есть ли на той странице якорь (#раздел), на который она ссылается. Адреса функций (/go/, /api/)
и админка не проверяются: их отдаёт Netlify, а не папка public/.
Запуск из корня сайта:  python3 checks/enlaces.py     Код выхода 1 = есть битые ссылки.
"""
import pathlib
import re
import sys
import urllib.parse

PUB = pathlib.Path(__file__).resolve().parent.parent / "public"
SKIP = ("/go/", "/api/", "/.netlify/", "/admin/")
ATTR = re.compile(r"""(?:href|src|action)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
IDS = re.compile(r"""\b(?:id|name)\s*=\s*(?:"([^"]+)"|'([^']+)')""", re.I)


def strip(html: str) -> str:
    html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    return re.sub(r"<script\b.*?</script>", "", html, flags=re.S | re.I)


def main() -> int:
    redirects = set()
    red = PUB / "_redirects"
    if red.exists():
        for line in red.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                redirects.add(line.split()[0].rstrip("/"))
    pages = [p for p in sorted(PUB.rglob("*.html")) if "admin" not in p.relative_to(PUB).parts]
    text = {p: strip(p.read_text(encoding="utf-8", errors="replace")) for p in pages}
    ids = {p: {a or b for a, b in IDS.findall(t)} for p, t in text.items()}
    bad, checked = [], 0
    for page, html in text.items():
        here = "/" + page.relative_to(PUB).as_posix()
        for a, b in ATTR.findall(html):
            url = (a or b).strip()
            if not url or url.startswith(("http://", "https://", "//", "mailto:", "tel:", "data:", "javascript:", "whatsapp:")):
                continue
            path, _, frag = url.partition("#")
            path = path.split("?", 1)[0]
            frag = urllib.parse.unquote(frag)
            if path.startswith(SKIP):
                continue
            if path == "":
                target = page                                    # "#раздел" на той же странице
            else:
                absolute = path if path.startswith("/") else urllib.parse.urljoin(here, path)
                target = PUB / urllib.parse.unquote(absolute).lstrip("/")
                if absolute.endswith("/") or target.is_dir():
                    target = target / "index.html"
                if not target.exists():
                    if absolute.rstrip("/") in redirects:
                        continue
                    bad.append((here, url, "нет такой страницы или файла"))
                    continue
            checked += 1
            if frag and not frag.startswith(":~:") and target.suffix == ".html":
                found = ids.get(target)
                if found is None:
                    found = {x or y for x, y in IDS.findall(strip(target.read_text(encoding="utf-8", errors="replace")))}
                    ids[target] = found
                if frag not in found:
                    bad.append((here, url, f"на странице нет якоря #{frag}"))
    print(f"Страниц: {len(pages)} · внутренних ссылок проверено: {checked} · битых: {len(bad)}")
    for here, url, why in bad[:200]:
        print(f"  {here}: {url} — {why}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
