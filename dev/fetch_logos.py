#!/usr/bin/env python3
"""Download each brand's own square icon (apple-touch-icon, web-manifest icon or favicon) from its official
site and save a 160x160 WebP for FinTienda's cards.

Usage: python3 -I fetch_logos.py <raw_dir> <out_dir> [slug ...]
Raw downloads stay in <raw_dir>/<slug>/ (untrusted, never executed); <raw_dir>/report.json says where each came from.
"""
import io
import json
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from PIL import Image

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
      "Accept-Language": "es-MX,es;q=0.9", "Accept": "text/html,image/avif,image/webp,image/png,*/*;q=0.8"}
SITES = {
    "abea": "https://www.abea.mx/", "alvos": "https://alvos.mx/", "bancoppel": "https://www.bancoppel.com/main/index.html",
    "bbva": "https://www.bbva.mx/", "credmex": "https://credmex.mx/", "finpay": "https://www.finpay.mx/",
    "klar": "https://www.klar.mx/", "lanu": "https://www.lanu.mx/", "mi-clip": "https://miclip.mx/",
    "nu": "https://nubank.com.mx/", "plamigo": "https://plamigo.mx/", "prestomin": "https://www.prestomin.mx/",
    "santander": "https://www.santander.com.mx/", "stori": "https://www.storicard.com/", "uala": "https://www.uala.mx/",
    "vexi": "https://www.vexi.mx/",
    "didi": "https://didifinance.com/tarjeta-de-credito", "hsbc": "https://www.hsbc.com.mx/",
    "invex": "https://www.invextarjetas.com.mx/", "mercado-pago": "https://www.mercadopago.com.mx/",
    "plata": "https://bancoplata.mx/es",
}
# icon addresses read in Chrome for sites that refuse plain HTTP clients
EXTRA = {"nu": ["https://nubank.com.mx/favicons/apple-touch-icon.png"]}
SIZE = 160


def get(url: str, limit: int = 4_000_000):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.geturl(), r.headers.get("content-type", ""), r.read(limit)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.manifest = [], None

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        a = {k: (v or "") for k, v in attrs}
        rel = a.get("rel", "").lower()
        if "manifest" in rel and a.get("href"):
            self.manifest = a["href"]
        elif "icon" in rel and a.get("href") and not a["href"].startswith("data:") and "mask-icon" not in rel:
            self.links.append((rel, a.get("sizes", ""), a["href"]))


def size_of(s: str) -> int:
    n = [int(x) for x in re.findall(r"(\d+)\s*x\s*\d+", s or "")]
    return max(n) if n else 0


def candidates(slug: str, base: str) -> list[tuple[str, str]]:
    cands, final = [], base
    try:
        final, _, body = get(base)
        p = Links()
        p.feed(body.decode("utf-8", "replace"))
        cands += [(urllib.parse.urljoin(final, h), r) for r, _, h in p.links]
        if p.manifest:
            mu = urllib.parse.urljoin(final, p.manifest)
            try:
                _, _, mb = get(mu)
                cands += [(urllib.parse.urljoin(mu, i.get("src", "")), "manifest")
                          for i in json.loads(mb.decode("utf-8", "replace")).get("icons", []) if i.get("src")]
            except Exception as ex:  # noqa: BLE001
                print(f"  {slug}: manifest — {ex}")
    except Exception as ex:  # noqa: BLE001
        print(f"  {slug}: page — {ex}")
    root = urllib.parse.urljoin(final, "/")
    cands += [(u, "guess") for u in EXTRA.get(slug, [])]
    cands += [(root + "apple-touch-icon.png", "guess"), (root + "favicon.ico", "guess")]
    seen, out = set(), []
    for u, r in cands:
        if u not in seen and u.startswith("http"):
            seen.add(u)
            out.append((u, r))
    return out[:12]


def open_image(data: bytes, ctype: str, url: str, tmp: Path) -> Image.Image:
    if "svg" in ctype or re.search(r"\.svg(\?|$)", url, re.I) or data.lstrip()[:5] in (b"<?xml", b"<svg "):
        src, png = tmp.with_suffix(".svg"), tmp.with_suffix(".svg.png")
        src.write_bytes(data)
        subprocess.run(["rsvg-convert", "-w", "512", "-h", "512", "-a", "-o", str(png), str(src)], check=True, timeout=30)
        return Image.open(png)
    im = Image.open(io.BytesIO(data))
    if im.format == "ICO":
        im.size = max(im.ico.sizes())  # largest frame
    return im


def main() -> None:
    raw, out = Path(sys.argv[1]), Path(sys.argv[2])
    only = set(sys.argv[3:])
    raw.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    report = json.loads((raw / "report.json").read_text()) if (raw / "report.json").exists() else {}
    for slug, base in SITES.items():
        if only and slug not in only:
            continue
        d = raw / slug
        d.mkdir(exist_ok=True)
        best = None
        for n, (url, rel) in enumerate(candidates(slug, base)):
            try:
                final, ctype, data = get(url)
                if not data or "text/html" in ctype:
                    continue
                tmp = d / f"cand{n}"
                tmp.write_bytes(data)
                im = open_image(data, ctype, url, tmp)
                w, h = im.size
                square = 0.85 <= w / h <= 1.18
                score = (square, min(min(w, h), 512), rel.startswith("apple") or rel == "manifest")
                print(f"  {slug}: {w}x{h} {rel:<22} {final[:110]}")
                if best is None or score > best[0]:
                    best = (score, im.convert("RGBA"), final, rel, (w, h))
            except Exception as ex:  # noqa: BLE001
                print(f"  {slug}: ✗ {url[:100]} — {str(ex)[:80]}")
        if not best:
            print(f"✗ {slug}: иконка не найдена")
            report[slug] = {"ok": False}
            continue
        im = best[1]
        w, h = im.size
        side = max(w, h)
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(im, ((side - w) // 2, (side - h) // 2))
        canvas = canvas.resize((SIZE, SIZE), Image.LANCZOS)
        canvas.save(out / f"{slug}.webp", "WEBP", quality=90, method=6)
        report[slug] = {"ok": True, "url": best[2], "rel": best[3], "size": list(best[4]), "file": f"{slug}.webp"}
        print(f"✓ {slug}: {best[4][0]}x{best[4][1]} из {best[2]}")
    (raw / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
