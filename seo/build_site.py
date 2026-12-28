#!/usr/bin/env python3
"""FinTienda build: content/ (edited in the admin at /admin/) -> public/.

Netlify runs it on every commit (see netlify.toml); locally: python3 seo/build_site.py
Standard library only (Python 3.10+). It writes:
  public/emisores/<slug>/index.html  product pages for entries with "publicar": true and no own "pagina"
  public/emisores/index.html         hub of all published companies
  public/index.html                  the blocks between <!--cms:…--> markers (hero, catalog, FAQ, JSON-LD) and the <head> texts
  public/blog/                       articles from content/articulos/*.md (built with geo_seo.py)
  netlify/lib/ofertas.gen.mjs        published cards for the functions: /go/<slug>/ (outbound redirect), /api/lead
                                     (known products) and the call-center sheet (brand names)
  public/sitemap.xml, llms.txt, llms-full.txt
A card or article with an error is skipped with a warning: one bad entry never takes the site down.
"""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import html
import http.server
import json
import os
import re
import shutil
import socketserver
import sys
import threading
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUB, CONTENT, SEO = ROOT / "public", ROOT / "content", ROOT / "seo"
sys.path.insert(0, str(SEO))
import geo_seo as G  # noqa: E402

CFG = json.loads((SEO / "site.json").read_text(encoding="utf-8"))
SITE = CFG["site_url"].rstrip("/")
TODAY = dt.date.today().isoformat()
GEN = '<meta name="generator" content="fintienda-build">'
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
TIPOS = {"tarjeta": "Tarjeta de crédito", "prestamo": "Préstamo en línea", "cuenta": "Cuenta digital"}
NAV = {"tarjeta": "tarjetas", "prestamo": "prestamos", "cuenta": "cuentas"}
WARN: list[str] = []
CHECK = ('<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="m5 12.5 4.2 4.2L19 7" stroke="#0E6B4E" '
         'stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>')
PRO = ('<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="10" fill="#E4F1EA"/>'
       '<path d="m7.5 12.3 3 3 6-6.3" stroke="#0E6B4E" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/></svg>')
CON = ('<svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="12" r="10" fill="#FFF4CF"/>'
       '<path d="M12 7.5v5.5M12 16.5v.01" stroke="#8A5A00" stroke-width="2.3" stroke-linecap="round"/></svg>')
OUT_REL = "sponsored noopener"  # internal /go/ link (robots.txt closes /go/): sponsored is enough, nofollow on internal links is an audit warning
VER = {"tarjeta": "Ver tarjeta y solicitar", "prestamo": "Ver préstamo y solicitar", "cuenta": "Ver cuenta y abrirla"}
BLOG = "/" + CFG.get("blog_path", "/blog/").strip("/") + "/"
LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def load_manifest() -> dict:
    """netlify/lib/providers/manifest.mjs: which products have an API integration and what step 2 asks."""
    try:
        t = (ROOT / "netlify" / "lib" / "providers" / "manifest.mjs").read_text(encoding="utf-8")
        return json.loads(re.search(r"/\*json:inicio\*/(.*?)/\*json:fin\*/", t, re.S).group(1))
    except Exception as ex:  # noqa: BLE001
        print(f"  ! manifest.mjs не прочитан ({ex}): страницы соберутся без шага 2")
        return {}


MANIFEST = load_manifest()
SETTINGS: dict = {}  # content/ajustes.json, loaded at the start of main()


def integration(slug: str) -> dict | None:
    for ident, d in MANIFEST.items():
        if slug in (d.get("productos") or []):
            return {"id": ident, **d}
    return None


def is_client(o: dict) -> bool:
    """We work with this company: the card has a tracking link or an API integration."""
    return bool(o.get("tracking_url") or integration(o["slug"]))


def steer_target(o: dict, by_slug: dict) -> dict | None:
    """The page of a company that is not a client can lead its visitors to a client's product: the form, the
    buttons and the legend on it are the client's, clearly named; the company's own data and the link to its
    official site stay. Admin: «Вести на клиента» in the card, or the default per type in «Настройки сайта»."""
    if is_client(o):
        return None
    own = str(o.get("alternativa") or "").strip().lower()
    if own == "no":
        return None
    alt = by_slug.get(own or str(SETTINGS.get(f"alternativa_{o['tipo']}") or "").strip().lower())
    if not alt or alt is o or not alt.get("publicar") or not is_client(alt):
        return None
    return alt


def reviewer() -> dict | None:
    r = SETTINGS.get("revisor") or {}
    return r if str(r.get("nombre") or "").strip() else None


def reviewer_html() -> str:
    r = reviewer()
    if not r:
        return ""
    name = f'<a href="{e(r["url"])}" rel="noopener">{e(r["nombre"])}</a>' if str(r.get("url") or "").startswith("http") else e(r["nombre"])
    return f'Revisado por {name}' + (f', {e(r["credencial"])}' if r.get("credencial") else "")


def form_mode(o: dict) -> str:
    """«Форма перед переходом» in the admin: si (default) | no | ab (half of the visitors see the form)."""
    v = o.get("pedir_datos")
    if v is False or str(v).lower() == "no":
        return "no"
    return "ab" if str(v).lower() == "ab" else "si"


def warn(msg: str) -> None:
    WARN.append(msg)
    print("  ! " + msg)


def e(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def fmt(text) -> str:
    """Escape, then two bits of markup editors can use: ^1 -> footnote mark, [text](url) -> link."""
    s = re.sub(r"\^(\d{1,2})", r"<sup>\1</sup>", e(text))

    def link(m):
        label, url = m.group(1), m.group(2)
        if url.startswith(("/", "#")):
            return f'<a href="{url}">{label}</a>'
        if url.startswith(("https://", "http://")):
            return f'<a href="{url}" rel="nofollow noopener">{label}</a>'
        return m.group(0)
    return LINK_RE.sub(link, s)


def plain(text) -> str:
    return re.sub(r"\^(\d{1,2})", "", LINK_RE.sub(r"\1", str(text or ""))).strip()


def fecha(iso: str) -> str:
    try:
        y, m, d = (int(x) for x in str(iso)[:10].split("-"))
        return f"{d} de {MESES[m - 1]} de {y}"
    except Exception:  # noqa: BLE001
        return str(iso)


def num(x):
    try:
        return float(x) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


# ─── content ──────────────────────────────────────────────────────────────────
def load_entries() -> list[dict]:
    out = []
    for f in sorted((CONTENT / "empresas").glob("*.json")):
        try:
            o = json.loads(f.read_text(encoding="utf-8"))
        except Exception as ex:  # noqa: BLE001
            warn(f"{f.name}: JSON с ошибкой ({ex}) — пропущен")
            continue
        o.setdefault("slug", f.stem)
        o["slug"] = str(o["slug"]).strip()
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", o["slug"]):
            warn(f"{f.name}: адрес «{o['slug']}» — только латиница, цифры и дефисы; пропущен")
            continue
        if o.get("tipo") not in TIPOS:
            warn(f"{f.name}: неизвестный тип «{o.get('tipo')}» — пропущен")
            continue
        for k in ("datos", "costos", "requisitos", "bueno", "considerar", "faq", "notas", "fuentes", "sync"):
            o[k] = [x for x in (o.get(k) or []) if x]
        o["empresa"] = o.get("empresa") or {}
        o["schema"] = o.get("schema") or {}
        o["pagina"] = (o.get("pagina") or "").strip()
        if o.get("publicar"):
            need = ["marca", "sitio", "cta", "datos"] + ([] if o["pagina"] else ["titulo", "descripcion", "h1", "lead"])
            missing = [k for k in need if not o.get(k)]
            if not (o["empresa"].get("razon_social")):
                missing.append("empresa.razon_social")
            if missing:
                warn(f"{f.name}: не заполнено {', '.join(missing)} — карточка не опубликована")
                o["publicar"] = False
                o["_motivo"] = "не заполнено: " + ", ".join(missing)
        out.append(o)
    slugs = [o["slug"] for o in out]
    for s in {s for s in slugs if slugs.count(s) > 1}:
        warn(f"адрес «{s}» используется в нескольких карточках — опубликована только первая")
        seen = False
        for o in out:
            if o["slug"] == s:
                if o["publicar"] and seen:
                    o["publicar"], o["_motivo"] = False, f"адрес «{s}» уже занят другой карточкой"
                seen = seen or o["publicar"]
    return sorted(out, key=lambda o: (int(num(o.get("orden")) or 100), o.get("marca", "").lower()))


def load_portada() -> dict:
    p = CONTENT / "portada.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as ex:  # noqa: BLE001
        warn(f"portada.json: {ex} — главная оставлена как была")
        return {}


def href_of(o: dict) -> str:
    return o["pagina"] or f"/emisores/{o['slug']}/"


def go_of(o: dict) -> str:
    return f"/go/{o['slug']}/"


def revisado(o: dict) -> str:
    return o.get("revisado") or TODAY


CSS_HREF = re.compile(r'href="/assets/fintienda\.css(?:\?v=[0-9a-f]+)?"')


def version_css() -> None:
    """/assets/* is cached for a year, so the stylesheet address carries a hash of its content: a changed file is a new
    address and returning visitors get the new rules. Runs over every built page at the end of the build."""
    css = PUB / "assets" / "fintienda.css"
    if not css.is_file():
        return
    v = hashlib.sha1(css.read_bytes()).hexdigest()[:10]
    for f in PUB.rglob("*.html"):
        if "admin" in f.relative_to(PUB).parts:
            continue
        t = f.read_text(encoding="utf-8")
        n = CSS_HREF.sub(f'href="/assets/fintienda.css?v={v}"', t)
        if n != t:
            f.write_text(n, encoding="utf-8")


# ─── page shell (copied from /metodologia/: header, footer, styles) ──────────
TPL = (PUB / "metodologia" / "index.html").read_text(encoding="utf-8")
NAV_RE = re.compile(r'<nav class="nav" aria-label="Principal">.*?</nav>', re.S)
HUB_SIDS = ("tarjetas", "prestamos", "cuentas")
TPL = NAV_RE.sub(lambda m: re.sub(r'href="/(' + "|".join(HUB_SIDS) + r')/"', r'href="/#\1"', m.group(0)), TPL, count=1)   # see hub_nav()
HS, HE = TPL.index("<head>") + len("<head>"), TPL.index("</head>")
MS, ME = TPL.index("<main>"), TPL.index("</main>") + len("</main>")


def page(path: str, title: str, desc: str, main_html: str, robots: str, ld: list | None = None,
         nav: str = "", own_faq: bool = False, script: str = "", og_image: str = "", nav_self: bool = False) -> None:
    url = SITE + path
    og_title = re.sub(r"\s*·\s*FinTienda$", "", title)
    h = TPL[HS:HE]
    h = re.sub(r"<title>.*?</title>", f"<title>{e(title)}</title>", h, flags=re.S)
    h = re.sub(r'<meta name="description" content="[^"]*">', f'<meta name="description" content="{e(desc)}">', h)
    h = re.sub(r'<link rel="canonical" href="[^"]*">', f'<link rel="canonical" href="{url}">', h)
    h = re.sub(r'<meta name="robots" content="[^"]*">', f'<meta name="robots" content="{robots}">', h)
    h = re.sub(r'<meta property="og:title" content="[^"]*">', f'<meta property="og:title" content="{e(og_title)}">', h)
    h = re.sub(r'<meta property="og:description" content="[^"]*">', f'<meta property="og:description" content="{e(desc)}">', h)
    h = re.sub(r'<meta property="og:url" content="[^"]*">', f'<meta property="og:url" content="{url}">', h)
    if og_image:
        img = SITE + og_image if og_image.startswith("/") else og_image
        h = re.sub(r'<meta property="og:image" content="[^"]*">', f'<meta property="og:image" content="{e(img)}">', h)
    h = h.rstrip() + "\n" + GEN + "\n"
    if ld:
        body = json.dumps({"@context": "https://schema.org", "@graph": ld}, ensure_ascii=False, indent=2).replace("</", "<\\/")
        h += f'<script type="application/ld+json">\n{body}\n</script>\n'
    top = TPL[HE:MS]
    if nav:
        top = top.replace(f'href="/#{nav}">', f'href="/#{nav}" aria-current="{"page" if nav_self else "true"}">', 1)
    if own_faq:
        top = top.replace('href="/#preguntas">', 'href="#preguntas">', 1)
    bottom = TPL[ME:]
    if script:
        bottom = bottom.replace("</body>", f"<script>\n{script.strip()}\n</script>\n</body>", 1)
    out = PUB / path.strip("/") / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(TPL[:HS] + h + top + main_html.strip() + "\n" + bottom, encoding="utf-8")


ORG = {"@type": "Organization", "@id": f"{SITE}/#organization", "name": CFG["name"], "legalName": CFG.get("legal_name", ""),
       "url": f"{SITE}/", "logo": {"@type": "ImageObject", "url": CFG.get("logo", "")}, "areaServed": CFG.get("area_served", ["MX"])}
if CFG.get("address"):
    ORG["address"] = {"@type": "PostalAddress", **CFG["address"]}
WEBSITE = {"@type": "WebSite", "@id": f"{SITE}/#website", "url": f"{SITE}/", "name": CFG["name"], "inLanguage": CFG.get("language", "es-MX"),
           "publisher": {"@id": f"{SITE}/#organization"}}


def crumbs_ld(items: list[tuple[str, str]]) -> dict:
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": n, "item": SITE + p} for i, (n, p) in enumerate(items, 1)]}


def faq_ld(url: str, faq: list[dict]) -> dict:
    return {"@type": "FAQPage", "@id": url + "#faq", "mainEntity": [
        {"@type": "Question", "name": plain(f["q"]), "acceptedAnswer": {"@type": "Answer", "text": plain(f["a"])}}
        for f in faq if f.get("q") and f.get("a")]}


def product_ld(o: dict, url: str) -> dict:
    s, emp = o["schema"], o["empresa"]
    kind = s.get("tipo") or {"tarjeta": "CreditCard", "prestamo": "LoanOrCredit", "cuenta": "FinancialProduct"}[o["tipo"]]
    p = {"@type": kind, "@id": url + "#producto", "name": o.get("producto") or o["marca"], "url": url, "areaServed": "MX",
         "provider": {"@type": "Organization", "name": o["marca"], "legalName": emp.get("razon_social", ""), "url": o["sitio"]}}
    if s.get("categoria"):
        p["category"] = s["categoria"]
    lo, hi = num(s.get("monto_min")), num(s.get("monto_max"))
    if lo is not None or hi is not None:
        p["amount"] = {"@type": "MonetaryAmount", "currency": "MXN", **({"minValue": lo} if lo is not None else {}),
                       **({"maxValue": hi} if hi is not None else {})}
    lo, hi = num(s.get("plazo_min_dias")), num(s.get("plazo_max_dias"))
    if lo is not None or hi is not None:
        p["loanTerm"] = {"@type": "QuantitativeValue", "unitCode": "DAY", **({"minValue": lo} if lo is not None else {}),
                         **({"maxValue": hi} if hi is not None else {})}
    lo, hi = num(s.get("cat_min")), num(s.get("cat_max"))
    if lo is not None and hi is not None:
        p["annualPercentageRate"] = {"@type": "QuantitativeValue", "minValue": lo, "maxValue": hi}
    elif lo is not None:
        p["annualPercentageRate"] = lo
    if o.get("leyenda"):
        p["feesAndCommissionsSpecification"] = plain(o["leyenda"])
    if o.get("imagen") or o.get("logo"):
        p["image"] = SITE + (o.get("imagen") or o.get("logo")) if str(o.get("imagen") or o.get("logo")).startswith("/") else (o.get("imagen") or o.get("logo"))
    return p


# ─── reusable bits of markup ─────────────────────────────────────────────────
def img_size(src: str) -> str:
    """ width/height attributes for a local PNG or WebP (the browser reserves the space: no layout shift). """
    try:
        b = (PUB / src.lstrip("/")).read_bytes()[:64]
        if b[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")
        elif b[:4] == b"RIFF" and b[8:12] == b"WEBP":
            kind = b[12:16]
            if kind == b"VP8X":
                w, h = int.from_bytes(b[24:27], "little") + 1, int.from_bytes(b[27:30], "little") + 1
            elif kind == b"VP8L":
                n = int.from_bytes(b[21:25], "little"); w, h = (n & 0x3FFF) + 1, ((n >> 14) & 0x3FFF) + 1
            else:
                w, h = int.from_bytes(b[26:28], "little") & 0x3FFF, int.from_bytes(b[28:30], "little") & 0x3FFF
        else:
            return ""
        return f' width="{w}" height="{h}"' if w and h else ""
    except Exception:  # noqa: BLE001
        return ""


def mark(o: dict, big: bool = False) -> str:
    if o.get("logo"):
        px = 72 if big else 48
        return f'<img class="{"brand-logo brand-logo-lg" if big else "brand-logo"}" src="{e(o["logo"])}" alt="{e(o["marca"])}" width="{px}" height="{px}" loading="lazy">'
    return f'<span class="{"mono mono-lg" if big else "mono"}" aria-hidden="true">{e(o["marca"][:1].upper())}</span>'


def facts(items: list[dict], cls: str = "facts") -> str:
    rows = "".join(f'<div><dt>{fmt(x.get("dt"))}</dt><dd>{fmt(x.get("dd"))}'
                   f'{"<small>" + fmt(x["small"]) + "</small>" if x.get("small") else ""}</dd></div>' for x in items)
    return f'<dl class="{cls}">{rows}</dl>'


def ticks(items: list, cls: str, label: str = "", visible: bool = False) -> str:
    lab = f' aria-label="{e(label)}"' if label else ""
    cap = f'<p class="small elig-cap"><b>{e(label)}:</b></p>' if label and visible else ""
    return cap + f'<ul class="{cls}"{lab}>' + "".join(f"<li>{CHECK}<span>{fmt(x)}</span></li>" for x in items) + "</ul>"


def pros_cons(o: dict) -> str:
    if not (o["bueno"] or o["considerar"]):
        return ""
    col = lambda t, items, icon: (f"<div><h3>{t}</h3><ul>" + "".join(f"<li>{icon}<span>{fmt(x)}</span></li>" for x in items)
                                  + "</ul></div>") if items else ""  # noqa: E731
    return '<div class="pc">' + col("Lo bueno", o["bueno"], PRO) + col("A considerar", o["considerar"], CON) + "</div>"


def faq_html(faq: list[dict]) -> str:
    return "\n".join(f'<details><summary>{fmt(f["q"])}</summary><div class="answer">{fmt(f["a"])}</div></details>'
                     for f in faq if f.get("q") and f.get("a"))


def cta_attrs(o: dict, place: str) -> str:
    return f'href="{go_of(o)}" rel="{OUT_REL}" data-offer="{e(o["slug"])}" data-cta="{place}"'


# ─── product page ─────────────────────────────────────────────────────────────
# One template for every product. The form is built from the card and from the integration manifest:
#   no API            → one step (name, surname, phone, e-mail) → /go/<slug>/ with our lead id
#   API integration   → step 1 + the fields of manifest "paso2" (and the explicit question) → the company's API
STAGING = os.getenv("SITE_ID") == "d0792aa5-e7d7-41e4-b3ff-c9c304809985"
PAGE_JS = """(function () {
  var pilot = __PILOT__;
  var $ = function (id) { return document.getElementById(id); };
  function track(ev, extra) { var o = { event: ev }; for (var k in extra || {}) o[k] = extra[k]; (window.dataLayer = window.dataLayer || []).push(o); }
  var main = document.querySelector("main[data-producto]"); if (!main) return;
  var P = main.getAttribute("data-producto"), GO = main.getAttribute("data-go"), MARCA = main.getAttribute("data-marca");
  var ORIGEN = main.getAttribute("data-origen") || "", PERFIL = {};
  try { PERFIL = JSON.parse(sessionStorage.getItem("ft_perfil") || "{}") || {}; } catch (e) { PERFIL = {}; }
  var form = $("lf"), f2 = $("f2"), apply = $("solicitud"), done = $("done"), hero = $("hero-cta"), sticky = $("sticky");
  var q = new URLSearchParams(window.__demoQuery || location.search), t0 = Date.now();
  function pick() { for (var i = 0; i < arguments.length; i++) { var v = q.get(arguments[i]); if (v) return v; } return ""; }

  // headline for the banner the person came from: ?ang=<key> or utm_content=<xx>_<key>_…
  var V = window.FT_VARIANTES || {}, ang = (pick("ang") || "").toLowerCase();
  if (!V[ang]) { var m = /^[a-z0-9]{1,8}_([a-z0-9]{1,12})_/i.exec(pick("utm_content")); ang = m && V[m[1].toLowerCase()] ? m[1].toLowerCase() : ""; }
  if (V[ang]) { $("h1").innerHTML = V[ang].h1; if (V[ang].lead && $("lead")) $("lead").innerHTML = V[ang].lead; }

  // through the form, or straight to the company: no form on this card, ?mode=redirect, or the "direct" arm
  // of an A/B test (half of the visitors, remembered on this device)
  var arm = "";
  if (form && main.getAttribute("data-ab") === "1") {
    try { arm = localStorage.getItem("ft_ab_" + P) || ""; } catch (e) {}
    if (arm !== "f" && arm !== "d") { arm = Math.random() < 0.5 ? "f" : "d"; try { localStorage.setItem("ft_ab_" + P, arm); } catch (e) {} }
    track("ab_arm", { offer: P, arm: arm });
  }
  var direct = !form || (!pilot && (pick("mode") === "redirect" || arm === "d"));
  // Google Ads click ids: this URL's, or the ones kept on this device (head script, ft_gclk); none if measurement is off
  var gk = { gclid: pick("gclid"), gbraid: pick("gbraid"), wbraid: pick("wbraid") };
  if (window.ftGclk) gk = window.ftGclk(gk);
  var attr = {
    clickid: pick("clickid", "trackid", "click_id"), pid: pick("pid", "pub_id", "sub_id"),
    utm_source: pick("utm_source"), utm_medium: pick("utm_medium"), utm_campaign: pick("utm_campaign"),
    utm_content: pick("utm_content"), utm_term: pick("utm_term"), ang: ang, ab: arm,
    fbclid: pick("fbclid"), gclid: gk.gclid || "", gbraid: gk.gbraid || "", wbraid: gk.wbraid || "", ttclid: pick("ttclid"),
    landing: location.href.split("#")[0].slice(0, 500), referrer: (document.referrer || "").slice(0, 500), mode: direct ? "redirect" : "form"
  };
  function goUrl(extra) {
    var u = new URLSearchParams(extra || {});
    ["clickid", "pid", "utm_campaign", "utm_content", "gclid", "gbraid", "wbraid"].forEach(function (k) { if (attr[k]) u.set(k, attr[k]); });
    var s = u.toString(); return GO + (s ? "?" + s : "");
  }
  var DIRECT = goUrl({ v: "d" });
  if (direct) {
    if (form && apply) { apply.hidden = true; var layout = document.querySelector(".offer-layout"); if (layout) layout.classList.add("direct"); }
    var why = $("why-sec"); if (why) why.hidden = true;
    document.querySelectorAll("a[data-offer]").forEach(function (a) { a.href = DIRECT; a.rel = "sponsored nofollow noopener"; });
  }

  // sticky button (phones): on whenever the main button is out of view and the form is not on screen
  if (sticky && hero && "IntersectionObserver" in window) {
    var heroSeen = true, formSeen = false, sa = sticky.querySelector("a");
    var upd = function () { var on = !heroSeen && !formSeen; sticky.classList.toggle("on", on); sticky.setAttribute("aria-hidden", on ? "false" : "true"); sa.tabIndex = on ? 0 : -1; };
    new IntersectionObserver(function (en) { heroSeen = en[0].isIntersecting; upd(); }, { threshold: 0.6 }).observe(hero);
    if (form && !direct) new IntersectionObserver(function (en) { formSeen = en[0].isIntersecting; upd(); }, { threshold: 0.1 }).observe(apply);
  }
  document.addEventListener("click", function (ev) {
    var l = ev.target.closest && ev.target.closest("a[data-offer]"); if (!l) return;
    track("offer_click", { offer: l.getAttribute("data-offer"), cta: l.getAttribute("data-cta") || "", angle: ang, mode: attr.mode });
    if (!direct && l.getAttribute("href") === "#solicitud") {
      ev.preventDefault();
      apply.scrollIntoView({ behavior: "smooth", block: "start" });
      setTimeout(function () { if (!done.hidden) return; var el = form.hidden ? f2.querySelector("input") : $("nombres"); if (el) el.focus({ preventScroll: true }); }, 500);
    }
  });
  // another brand's page: one question changes the argument for the client's product, and the answer travels with the lead
  var G = window.FT_GANCHOS || {};
  document.querySelectorAll("[data-quiz]").forEach(function (b) {
    b.addEventListener("click", function () {
      var k = b.getAttribute("data-quiz"), v = b.getAttribute("data-v"); PERFIL[k] = v;
      try { sessionStorage.setItem("ft_perfil", JSON.stringify(PERFIL)); } catch (e) {}
      document.querySelectorAll('[data-quiz="' + k + '"]').forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
      var txt = k === "historial" ? (v === "si" ? G.con_historial : G.sin_historial) : ""; if (txt && $("gancho")) $("gancho").innerHTML = txt;
      track("quiz_answer", { offer: P, origen: ORIGEN, pregunta: k, valor: v });
    });
  });
  // "before you go": the first click on a link to the other company's site shows the client's product once
  var panel = $("salida"), shown = false;
  if (panel) {
    document.addEventListener("click", function (ev) {
      var a = ev.target.closest && ev.target.closest("a[data-salida]"); if (!a || shown) return;
      ev.preventDefault(); shown = true;
      $("salida-go").href = a.href; panel.hidden = false; if (sticky) sticky.style.display = "none"; $("salida-go").focus();
      track("exit_panel", { offer: P, origen: ORIGEN });
    });
    var closePanel = function () { panel.hidden = true; if (sticky) sticky.style.display = ""; };
    $("salida-x").addEventListener("click", closePanel);
    panel.addEventListener("click", function (ev) { if (ev.target.closest("a")) closePanel(); });
  }
  if (!form || direct) return;

  // ---- form -------------------------------------------------------------------------------------------
  var CAMPOS = (form.getAttribute("data-campos") || "").split(",").filter(Boolean), PREG = form.getAttribute("data-pregunta") === "1";
  var TITLE0 = $("apply-title").textContent, SUB0 = $("apply-sub").textContent, leadId = null;
  function setErr(name, msg) {
    var el = $("e-" + name), input = $(name); if (el) el.textContent = msg || "";
    if (input) input.setAttribute("aria-invalid", msg ? "true" : "false");
    if (name === "ofertas" && $("ask")) $("ask").classList.toggle("bad", !!msg);
  }
  function showErrors(fields) { var first = null; for (var k in fields) { setErr(k, fields[k]); if (!first) first = $(k) || (k === "ofertas" ? $("ofr-si") : null); } if (first) first.focus(); }
  function busy(btn, on) { if (!btn.getAttribute("data-label")) btn.setAttribute("data-label", btn.textContent); btn.disabled = on; btn.textContent = on ? "Enviando…" : btn.getAttribute("data-label"); }
  function post(url, body) {
    return fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body), credentials: "same-origin" })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { j._status = r.status; return j; }); });
  }
  function directLink(box, msg) {
    var a = document.createElement("a");
    box.textContent = msg + " "; a.href = DIRECT; a.rel = "sponsored nofollow noopener"; a.textContent = "Continuar directo en " + MARCA; box.appendChild(a);
  }
  function leave(url) {
    form.hidden = true; if (f2) f2.hidden = true; done.hidden = false;
    if ($("step-label")) { $("step-label").textContent = "Listo"; $("bar").style.width = "100%"; }
    $("done-link").href = url;
    track("redirect_offer", { offer: P, angle: ang });
    setTimeout(function () { location.href = url; }, 700);
  }
  var digits = function (v) { return String(v || "").replace(/\\D/g, ""); };
  function phone10(v) { var d = digits(v); if (d.length === 13 && d.indexOf("521") === 0) d = d.slice(3); else if (d.length === 12 && d.indexOf("52") === 0) d = d.slice(2); return d; }
  var NAME = /^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ' .-]{2,}$/, EMAIL = /^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$/;
  var CURP_RE = /^[A-Z][AEIOUX][A-Z]{2}\\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\\d|3[01])[HMX](AS|BC|BS|CC|CL|CM|CS|CH|DF|DG|GT|GR|HG|JC|MC|MN|MS|NT|NL|OC|PL|QT|QR|SP|SL|SR|TC|TS|TL|VZ|YN|ZS|NE)[B-DF-HJ-NP-TV-Z]{3}[0-9A-Z]\\d$/;
  function curpError(c) {
    if (c.length !== 18) return "La CURP tiene 18 caracteres.";
    if (!CURP_RE.test(c)) return "Revisa tu CURP: el formato no es válido.";
    var dict = "0123456789ABCDEFGHIJKLMNÑOPQRSTUVWXYZ", s = 0;
    for (var i = 0; i < 17; i++) s += dict.indexOf(c.charAt(i)) * (18 - i);
    var dv = 10 - (s % 10); if (dv === 10) dv = 0;
    if (dv !== Number(c.charAt(17))) return "Revisa tu CURP: parece tener un error de captura.";
    var y = (/\\d/.test(c.charAt(16)) ? 1900 : 2000) + Number(c.substr(4, 2)), mo = Number(c.substr(6, 2)), d = Number(c.substr(8, 2));
    var now = new Date(), age = now.getFullYear() - y; if (now.getMonth() + 1 < mo || (now.getMonth() + 1 === mo && now.getDate() < d)) age--;
    return age < 18 ? "Debes ser mayor de 18 años para solicitar." : "";
  }
  // checks and clean-up for every field the form may have (step 1 and the step-2 fields of lib/fields.mjs)
  var FIELD_CHECKS = {
    nombres: function (v) { return NAME.test(v.trim()) ? "" : "Escribe tu nombre."; },
    ap_paterno: function (v) { return NAME.test(v.trim()) ? "" : "Escribe tu apellido paterno."; },
    ap_materno: function (v) { return !v.trim() || NAME.test(v.trim()) ? "" : "Revisa tu apellido materno."; },
    celular: function (v) {
      if (pilot) return /^[+][1-9][0-9]{7,14}$/.test(v.replace(/[\\s().-]/g, "")) ? "" : "Incluye + y el código de país (8 a 15 dígitos).";
      var d = phone10(v); return /^\\d{10}$/.test(d) && !/^(\\d)\\1{9}$/.test(d) ? "" : "Escribe tu celular a 10 dígitos."; },
    email: function (v) { return EMAIL.test(v.trim()) ? "" : "Escribe un correo válido, por ejemplo nombre@gmail.com."; },
    curp: function (v) { return curpError(v.toUpperCase().replace(/\\s/g, "")); },
    cp: function (v) { var c = digits(v); return /^\\d{5}$/.test(c) && c.indexOf("00") !== 0 ? "" : "Escribe un código postal de 5 dígitos."; }
  };
  var FIELD_SEND = { curp: function (v) { return v.toUpperCase().replace(/\\s/g, ""); }, cp: digits };
  var STEP1 = ["nombres", "ap_paterno", "ap_materno", "celular", "email"].filter(function (k) { return !!$(k); });
  STEP1.concat(CAMPOS).forEach(function (k) {
    var el = $(k); if (!el || !FIELD_CHECKS[k]) return;
    el.addEventListener("blur", function () { if (el.value.trim()) setErr(k, FIELD_CHECKS[k](el.value)); });
    el.addEventListener("input", function () { setErr(k, ""); });
  });
  $("consent").addEventListener("change", function () { setErr("consent", ""); });
  document.querySelectorAll('input[name="ofertas"][type="radio"]').forEach(function (r) { r.addEventListener("change", function () { setErr("ofertas", ""); track("ofertas_choice", { offer: P, value: r.value }); }); });
  if (pilot) {
    var tel = $("celular");
    tel.inputMode = "tel"; tel.autocomplete = "tel"; tel.maxLength = 40;
    tel.placeholder = "+52 55 1234 5678";
    tel.labels[0].textContent = "Celular con código de país (+)";
  } else $("celular").addEventListener("input", function (ev) {
    var d = digits(ev.target.value).slice(0, 12);
    if (d.length > 10 && d.indexOf("52") === 0) d = d.slice(d.length - 10);
    d = d.slice(0, 10);
    ev.target.value = d.length > 6 ? d.slice(0, 2) + " " + d.slice(2, 6) + " " + d.slice(6) : d.length > 2 ? d.slice(0, 2) + " " + d.slice(2) : d;
  });
  var DOMAINS = ["gmail.com", "hotmail.com", "outlook.com", "yahoo.com", "icloud.com", "live.com.mx", "hotmail.es", "yahoo.com.mx", "outlook.es"];
  function lev(a, b) { var m = [], i, j; for (i = 0; i <= b.length; i++) m[i] = [i]; for (j = 0; j <= a.length; j++) m[0][j] = j; for (i = 1; i <= b.length; i++) for (j = 1; j <= a.length; j++) m[i][j] = Math.min(m[i - 1][j] + 1, m[i][j - 1] + 1, m[i - 1][j - 1] + (b[i - 1] === a[j - 1] ? 0 : 1)); return m[b.length][a.length]; }
  $("email").addEventListener("blur", function () {
    var v = $("email").value.trim().toLowerCase(), at = v.lastIndexOf("@"), box = $("s-email"); box.textContent = "";
    if (at < 1) return; var dom = v.slice(at + 1); if (DOMAINS.indexOf(dom) >= 0) return;
    var best = null, bd = 3; DOMAINS.forEach(function (d) { var x = lev(dom, d); if (x < bd) { bd = x; best = d; } });
    if (best && bd <= 2) {
      var fixed = v.slice(0, at + 1) + best, btn = document.createElement("button");
      btn.type = "button"; btn.textContent = fixed;
      btn.onclick = function () { $("email").value = fixed; box.textContent = ""; setErr("email", ""); };
      box.appendChild(document.createTextNode("¿Quisiste decir ")); box.appendChild(btn); box.appendChild(document.createTextNode("?"));
    }
  });
  if ($("curp")) $("curp").addEventListener("input", function (ev) {
    var p = ev.target.selectionStart; ev.target.value = ev.target.value.toUpperCase().replace(/[^A-ZÑ0-9]/g, "").slice(0, 18);
    try { ev.target.setSelectionRange(p, p); } catch (x) {}
    if ($("curp-count")) $("curp-count").textContent = ev.target.value.length + "/18";
  });
  if ($("cp")) $("cp").addEventListener("input", function (ev) { ev.target.value = digits(ev.target.value).slice(0, 5); });

  function step(n) {
    if (!$("step-label")) return;
    $("step-label").textContent = "Paso " + n + " de 2"; $("bar").style.width = n === 1 ? "50%" : "88%";
  }
  function toStep1() { f2.hidden = true; form.hidden = false; step(1); $("apply-title").textContent = TITLE0; $("apply-sub").textContent = SUB0; }
  function send1() {
    if (pilot && $("b1").disabled) return;
    $("m1").textContent = "";
    var f = {};
    STEP1.forEach(function (k) { var x = FIELD_CHECKS[k]($(k).value); setErr(k, x); if (x) f[k] = x; });
    if (!$("consent").checked) { f.consent = "Necesitamos tu autorización para continuar."; setErr("consent", f.consent); }
    if (Object.keys(f).length) { showErrors(f); track("form_error", { offer: P, step: 1 }); return; }
    var b = $("b1"); busy(b, true);
    var body = { producto: P, celular: $("celular").value, consent: true, website: form.website.value, t_ms: Date.now() - t0, attribution: attr };
    ["nombres", "ap_paterno", "ap_materno", "email"].forEach(function (k) { if ($(k)) body[k] = $(k).value.trim(); });
    if ($("ofertas")) body.ofertas = $("ofertas").checked;
    if (ORIGEN) body.origen = ORIGEN;
    if (Object.keys(PERFIL).length) body.perfil = PERFIL;
    post("/api/lead", body).then(function (r) {
      busy(b, false);
      if (r._status === 200 && r.lead_id) {
        if (pilot && r.staging) {
          var notes = {
            created: "FlameReach registró al participante.",
            updated: "FlameReach actualizó al participante.",
            disabled: "Sin envío a FlameReach.",
            skipped: "Envío omitido por duplicado o exclusión.",
            no_key: "Falta la clave de la API de FlameReach.",
            auth_401: "FlameReach rechazó el acceso (401).",
            auth_403: "FlameReach rechazó el acceso (403).",
            rejected: "FlameReach rechazó la solicitud.",
            storage_error: "No se pudo reservar el envío."
          };
          $("m1").textContent = "Solicitud de prueba guardada. " +
            (notes[r.flow] || "Envío sin confirmar. Revisa FlameReach antes de volver a intentarlo.");
          b.disabled = true;
          return;
        }
        leadId = r.lead_id; track("form_step1", { offer: P, angle: ang, ofertas: !!body.ofertas });
        if ((r.siguiente || (f2 ? "paso2" : "redirigir")) === "paso2" && f2) {
          form.hidden = true; f2.hidden = false; step(2);
          $("apply-title").textContent = "Un paso más, " + $("nombres").value.trim().split(" ")[0];
          $("apply-sub").textContent = "Con estos datos adelantamos tu solicitud en " + MARCA + ".";
          var first = f2.querySelector("input"); if (first) first.focus();
        } else leave(r.redirect || goUrl({ l: leadId, v: "f" }));
      } else if (r._status === 400 && r.fields) showErrors(r.fields);
      else if (pilot) $("m1").textContent = "No se confirmó el registro de prueba (HTTP " + r._status + ").";
      else directLink($("m1"), r.message || "No pudimos guardar tus datos.");
    }).catch(function () {
      busy(b, false);
      if (pilot) { b.disabled = true; $("m1").textContent = "Conexión interrumpida. Verifica el registro antes de repetir."; }
      else directLink($("m1"), "Hubo un problema de conexión.");
    });
  }
  function send2() {
    $("m2").textContent = "";
    var f = {}, body = { lead_id: leadId };
    CAMPOS.forEach(function (k) { var x = FIELD_CHECKS[k] ? FIELD_CHECKS[k]($(k).value) : ""; setErr(k, x); if (x) f[k] = x; body[k] = (FIELD_SEND[k] || String)($(k).value); });
    if (PREG) {
      var r0 = document.querySelector('input[name="ofertas"][type="radio"]:checked'); body.ofertas = r0 ? r0.value : "";
      if (!body.ofertas) { f.ofertas = "Elige una opción para continuar."; setErr("ofertas", f.ofertas); }
    }
    if (Object.keys(f).length) { showErrors(f); track("form_error", { offer: P, step: 2 }); return; }
    var b = $("b2"); busy(b, true);
    post("/api/solicitud", body).then(function (r) {
      busy(b, false);
      if (r._status === 200 && r.redirect) { track("form_step2", { offer: P, angle: ang, api: !!r.api, ofertas: body.ofertas || "" }); leave(r.redirect); }
      else if (r._status === 400 && r.fields) showErrors(r.fields);
      else if (r._status === 404) { toStep1(); $("m1").textContent = r.message || "Vuelve a llenar tus datos, por favor."; }
      else leave(DIRECT);
    }).catch(function () { busy(b, false); leave(DIRECT); });
  }
  // Enter moves to the next text field, then sends (no reliance on <form> submission: works in embedded previews too)
  function onEnter(fm, action) {
    fm.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter" || ev.target.tagName !== "INPUT" || ev.target.type === "checkbox") return;
      ev.preventDefault();
      if (ev.target.type === "radio") { ev.target.checked = true; setErr("ofertas", ""); action(); return; }
      var inputs = [].slice.call(fm.querySelectorAll("input:not(.hp):not([type=checkbox]):not([type=radio])")), i = inputs.indexOf(ev.target);
      if (i >= 0 && i < inputs.length - 1) inputs[i + 1].focus(); else action();
    });
    fm.addEventListener("submit", function (ev) { ev.preventDefault(); action(); });
  }
  $("b1").addEventListener("click", send1); onEnter(form, send1);
  if (f2) {
    $("b2").addEventListener("click", send2); onEnter(f2, send2);
    $("back1").addEventListener("click", function () { toStep1(); $("nombres").focus(); });
  }
})();""".replace("__PILOT__", json.dumps(STAGING))

TRUST_ICONS = ['<svg viewBox="0 0 24 24" fill="none" stroke="#0E6B4E" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 12.5 12.5 20.5a2 2 0 0 1-2.8 0L3.5 14.3a2 2 0 0 1 0-2.8L11.5 3.5H19a1.5 1.5 0 0 1 1.5 1.5z"/><circle cx="15.5" cy="8.5" r="1.4"/></svg>', '<svg viewBox="0 0 24 24" fill="none" stroke="#0E6B4E" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 13.5V12a8 8 0 0 1 16 0v1.5"/><rect x="3" y="13" width="4.5" height="6.5" rx="1.6"/><rect x="16.5" y="13" width="4.5" height="6.5" rx="1.6"/></svg>', '<svg viewBox="0 0 24 24" fill="none" stroke="#0E6B4E" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4.5" y="10.5" width="15" height="10" rx="2.5"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/></svg>']

# markup of the step-2 fields an integration may ask for (same names as netlify/lib/fields.mjs)
FIELD_HTML = {
    "curp": ('<div class="field"><label for="curp">CURP</label><input id="curp" name="curp" autocomplete="off" autocapitalize="characters" '
             'spellcheck="false" maxlength="18" placeholder="18 caracteres" enterkeyhint="next"><span class="err" id="e-curp"></span>'
             '<div class="hintline"><a href="https://www.gob.mx/curp/" target="_blank" rel="noopener">¿No la recuerdas? Consúltala aquí</a>'
             '<span id="curp-count">0/18</span></div></div>'),
    "cp": ('<div class="field"><label for="cp">Código postal</label><input id="cp" name="cp" inputmode="numeric" autocomplete="postal-code" '
           'maxlength="5" placeholder="5 dígitos" enterkeyhint="done"><span class="err" id="e-cp"></span></div>'),
}
INPUT = {
    "nombres": '<div class="field"><label for="nombres">Nombre(s)</label><input id="nombres" name="nombres" autocomplete="given-name" enterkeyhint="next" maxlength="100"><span class="err" id="e-nombres"></span></div>',
    "ap_paterno": '<div class="field"><label for="ap_paterno">Apellido paterno</label><input id="ap_paterno" name="ap_paterno" autocomplete="family-name" enterkeyhint="next" maxlength="50"><span class="err" id="e-ap_paterno"></span></div>',
    "ap_materno": '<div class="field"><label for="ap_materno">Apellido materno</label><input id="ap_materno" name="ap_materno" placeholder="Opcional" enterkeyhint="next" maxlength="50"><span class="err" id="e-ap_materno"></span></div>',
    "celular": '<div class="field"><label for="celular">Celular</label><input id="celular" name="celular" type="tel" inputmode="numeric" autocomplete="tel-national" placeholder="55 1234 5678" enterkeyhint="next" maxlength="16"><span class="err" id="e-celular"></span></div>',
    "email": '<div class="field"><label for="email">Correo electrónico</label><input id="email" name="email" type="email" inputmode="email" autocomplete="email" placeholder="nombre@correo.com" enterkeyhint="go" maxlength="150"><span class="err" id="e-email"></span><span class="suggest" id="s-email"></span></div>',
}
PRIV = '<a href="/privacidad/" target="_blank" rel="noopener">Aviso de Privacidad</a>'
HONEYPOT = '<input class="hp" type="text" name="website" tabindex="-1" autocomplete="off" aria-hidden="true">'


def form_two(o: dict, integ: dict | None) -> bool:
    """True when the form has a second step, i.e. the data really goes to the company's API (same rule as lead_form)."""
    campos = [c for c in ((integ or {}).get("paso2") or []) if c in FIELD_HTML]
    return bool(campos or (integ or {}).get("pregunta_rechazo"))


def lead_form(o: dict, integ: dict | None, origen: dict | None = None) -> str:
    """The application box of a product page: step 1, step 2 when the integration asks for more, and the hand-off."""
    marca = e(o["marca"])
    cuenta = o["tipo"] == "cuenta"
    fx = o.get("formulario") or {}
    campos = [c for c in ((integ or {}).get("paso2") or []) if c in FIELD_HTML]
    pregunta = bool((integ or {}).get("pregunta_rechazo"))
    two = bool(campos or pregunta)
    title = fx.get("titulo") or (("Abre tu cuenta en " if cuenta else "Solicita en ") + o["marca"])
    sub = fx.get("sub") or (f"Son 2 pasos aquí. Después terminas en {o['marca']}." if two else
                            f"Déjanos tus datos y te llevamos al sitio de {o['marca']}. Si algo se atora, te ayudamos.")
    # Only a two-step form hands the data to the company's API. A one-step form of an integration (short form while
    # the API is not connected) keeps the data with us and sends the person to the company's site, like a product
    # without an API, so the consent and the note say exactly that.
    if integ and two:  # the company's API receives the data: full name, and the consent says so
        fields = INPUT["nombres"] + f'<div class="two">{INPUT["ap_paterno"]}{INPUT["ap_materno"]}</div>' + INPUT["celular"] + INPUT["email"]
        consent = (f"Acepto el {PRIV} y autorizo a FinTienda a usar mis datos para iniciar mi solicitud, compartirlos con {marca}, "
                   "conocer su estatus y contactarme por llamada, SMS o WhatsApp para darle seguimiento.")
        small = f"Tus datos solo se comparten con {marca} para tu solicitud."
        b1 = "Continuar" if two else f"Continuar en {marca}"
    else:
        fields = f'<div class="two">{INPUT["nombres"]}{INPUT["ap_paterno"]}</div>' + INPUT["celular"] + INPUT["email"]
        consent = f"Acepto el {PRIV} y autorizo a FinTienda a contactarme por llamada, SMS, WhatsApp o correo para dar seguimiento a esta solicitud."
        small = (f"No te pedimos CURP ni documentos. Tus datos se quedan en FinTienda: no los enviamos a {marca}; "
                 f"en su sitio vas a {'abrir tu cuenta' if cuenta else 'terminar tu solicitud'}.")
        b1 = f"Continuar en {marca}"
    optional = ("" if pregunta else '<label class="consent consent-opt"><input type="checkbox" id="ofertas" name="ofertas">'
                "<span>Quiero recibir otras opciones de tarjetas y préstamos. Opcional.</span></label>")
    notice = (f'<p class="notice">Esta solicitud es para <b>{fmt(o.get("producto") or o["marca"])}</b>, de {marca}. '
              f'No es una solicitud de {fmt(origen.get("producto") or origen["marca"])}.</p>' if origen else "")
    stepline = '<div class="stepline"><span id="step-label">Paso 1 de 2</span><div class="bar"><i id="bar"></i></div></div>' if two else ""
    step2 = ""
    if two:
        ask = (f"""<fieldset class="ask" id="ask" aria-describedby="ask-note">
              <legend>Si {marca} no aprueba tu solicitud, ¿te llamamos para ofrecerte otras opciones?</legend>
              <p class="ask-note" id="ask-note">Solo en ese caso, con tarjetas o préstamos de otras empresas con las que trabajamos. Sin spam: puedes pedirnos que dejemos de llamarte cuando quieras.</p>
              <div class="choice">
                <label class="opt"><input type="radio" name="ofertas" value="si" id="ofr-si"><span>Sí, llámenme</span></label>
                <label class="opt"><input type="radio" name="ofertas" value="no" id="ofr-no"><span>No, solo {marca}</span></label>
              </div>
              <span class="err" id="e-ofertas" role="alert"></span>
            </fieldset>""" if pregunta else "")
        step2 = f"""
        <form id="f2" novalidate hidden>
          <div class="f">
            {"".join(FIELD_HTML[c] for c in campos)}
            {ask}
          </div>
          <button class="btn" type="button" id="b2">Continuar en {marca}</button>
          <p class="formmsg" id="m2" role="alert"></p>
          <button class="linkbtn" type="button" id="back1">Editar mis datos</button>
          <p class="small">{fmt(fx.get("nota") or f"En {o['marca']} terminas tu solicitud.")}</p>
        </form>"""
    return f"""<h2 id="apply-title">{fmt(title)}</h2>
        <p class="sub" id="apply-sub">{fmt(sub)}</p>
        {notice}
        {stepline}
        <form id="lf" novalidate autocomplete="on" data-campos="{",".join(campos)}" data-pregunta="{1 if pregunta else 0}">
          <div class="f">
            {fields}
            <label class="consent"><input type="checkbox" id="consent" name="consent"><span>{consent}</span></label>
            <span class="err" id="e-consent"></span>
            {optional}
            {HONEYPOT}
          </div>
          <button class="btn" type="button" id="b1">{b1}</button>
          <p class="formmsg" id="m1" role="alert"></p>
          <p class="small">{small}</p>
        </form>{step2}
        <div class="done" id="done" hidden aria-live="polite">
          <div class="spin" aria-hidden="true"></div>
          <h3>Listo, te llevamos a {marca}</h3>
          <p>{"Abre tu cuenta" if cuenta else "Termina tu solicitud"} en su sitio. Si no avanza, <a id="done-link" href="{go_of(o)}" rel="{OUT_REL}">toca aquí</a>.</p>
        </div>"""


# ─── sources with evidence ────────────────────────────────────────────────────
# Registries that only have a search form: a link to them proves nothing by itself, so the card must hold
# what to type (consulta) and a dated capture of the result (capturas).
BUSCADORES = ("webapps.condusef.gob.mx", "rpca.profeco.gob.mx", "registros.condusef.gob.mx")


# /assets/* is cached for a year and fintienda.css has no version in its name, so returning visitors would not get new
# rules: the few rules of this block travel with the page. The stylesheet address is versioned now (version_css); new rules can go to fintienda.css.
SRC_CSS = ("<style>.sources .src-how{display:block;font-size:13.5px;color:var(--gris);margin-top:2px}"
           ".sources .src-arch{display:inline-block;font-size:13.5px;margin-left:6px}"
           ".sources .cap{margin-top:6px;font-size:14px}"
           ".sources .cap summary{cursor:pointer;color:var(--verde);font-weight:600;width:fit-content}"
           ".sources .cap figure{margin:10px 0 4px}"
           ".sources .cap img{display:block;max-width:100%;height:auto;border:1px solid #d9ddd6;border-radius:8px}"
           ".sources .cap figcaption{font-size:13px;color:var(--gris);margin-top:4px}</style>")


def es_buscador(x: dict) -> bool:
    u = urllib.parse.urlparse(str(x.get("url") or ""))
    tipo = str(x.get("tipo") or "").strip().lower()
    if tipo == "directa":  # a document inside a registry, with its own address
        return False
    return tipo == "buscador" or (u.netloc.lower() in BUSCADORES and not u.query)


def source_li(o: dict, x: dict) -> str:
    """One source: the link, how to repeat the check when the registry is a search form, the dated capture
    (public only for government registries) and the archived copy."""
    out = f'<a href="{e(x["url"])}" rel="nofollow noopener">{e(x.get("txt") or x["url"])}</a>'
    if es_buscador(x) and x.get("consulta"):
        out += f' <span class="src-how">Es un buscador, no una ficha: {fmt(x["consulta"])}</span>'
    if x.get("archivo"):
        f_arch = str(x.get("archivo_fecha") or "")[:10]
        out += (f' <a class="src-arch" href="{e(x["archivo"])}" rel="nofollow noopener">Copia archivada'
                + (f' del {fecha(f_arch)}' if f_arch else "") + "</a>")
    caps = [c for c in (x.get("capturas") or []) if c and c.get("src")]
    if caps:
        f_cap = str(x.get("fecha") or "")[:10]
        figs = "".join(
            f'<figure><a href="{e(c["src"])}"><img src="{e(c["src"])}" alt="Captura de pantalla: {e(plain(c.get("txt") or "").split(". ")[0])}" loading="lazy"{img_size(c["src"])}></a>'
            f'<figcaption>{fmt(c.get("txt") or "")}</figcaption></figure>' for c in caps)
        out += (f'<details class="cap"><summary>Ver captura{"s" if len(caps) > 1 else ""}'
                + (f' del {fecha(f_cap)}' if f_cap else "") + f'</summary>{figs}</details>')
    return f"<li>{out}</li>"


def check_sources(entries: list[dict]) -> None:
    """Protocol of 17.12.2026: a registry without direct links needs the query and a capture; capture files must exist."""
    for o in entries:
        if not o.get("publicar") or o.get("pagina"):
            continue
        for x in o.get("fuentes") or []:
            if not x.get("url"):
                continue
            caps = [c for c in (x.get("capturas") or []) if c and c.get("src")]
            if es_buscador(x) and not (x.get("consulta") and caps and x.get("fecha")):
                warn(f"{o['slug']}: источник-реестр {x['url']} без запроса, даты или скриншота (протокол источников)")
            for c in caps:
                if not (PUB / str(c["src"]).lstrip("/")).is_file():
                    warn(f"{o['slug']}: нет файла скриншота {c['src']}")
            if x.get("archivo") and not str(x["archivo"]).startswith("https://web.archive.org/web/"):
                warn(f"{o['slug']}: архивная копия должна быть ссылкой web.archive.org/web/… ({x['archivo']})")



REL_MARK = "<!--ft:rel-->"   # filled by related_blocks() once the lists, the hubs and the articles of this run are known


def product_page(o: dict, by_slug: dict) -> None:
    emp, url, marca = o["empresa"], f"{SITE}/emisores/{o['slug']}/", o["marca"]
    cuenta = o["tipo"] == "cuenta"
    alt = steer_target(o, by_slug)
    fo = alt or o  # the card whose form, buttons and short legend this page uses
    fm = fo["marca"]
    integ = integration(fo["slug"])
    mode = form_mode(fo)
    form = mode != "no"
    rev = revisado(o)
    salida = " data-salida" if alt else ""
    cta_txt = f"Solicitar {fm} en línea" if alt else o["cta"]
    card_img = (f'<img src="{e(o["imagen"])}" alt="{e(o.get("producto") or marca)}"{img_size(o["imagen"])}>' if o.get("imagen") else mark(o, True))
    issuer_logo = (f'<img class="brand-logo brand-logo-xs" src="{e(o["logo"])}" alt="" width="24" height="24" loading="lazy">'
                   if o.get("logo") and o.get("imagen") else "")
    who_rows = [("Razón social", emp.get("razon_social")), ("Tipo de empresa", emp.get("figura")), ("Registro", emp.get("registro")),
                ("Domicilio", emp.get("domicilio"))]
    who = "".join(f'<div><dt>{t}</dt><dd class="txt">{fmt(v)}</dd></div>' for t, v in who_rows if v)
    who += f'<div><dt>Sitio oficial</dt><dd class="txt"><a href="{e(o["sitio"])}"{salida} rel="nofollow noopener">{e(o.get("sitio_txt") or o["sitio"])}</a></dd></div>'
    sis = by_slug.get(emp.get("hermana") or "")
    if sis and sis.get("publicar"):
        who += f'<div><dt>Misma empresa que</dt><dd class="txt"><a href="{href_of(sis)}" data-offer="{e(sis["slug"])}" data-cta="hermana">{e(sis["marca"])}</a></dd></div>'
    steps = ([("Revisa los costos", "Comisiones, requisitos y quién guarda tu dinero, en esta página."),
              (f"Abre tu cuenta en {o.get('sitio_txt') or marca}", "Descargas la app, registras tu celular y verificas tu identidad."),
              ("Lee los términos", "Revisa comisiones y condiciones antes de usarla.")] if cuenta else
             [("Revisa los costos", "Anualidad, CAT, tasa y requisitos, en esta página."),
              (f"Solicita en {o.get('sitio_txt') or marca}", f"Llenas tu solicitud en su sitio o app; {marca} revisa tu historial y decide."),
              ("Lee tu contrato", "Antes de aceptar, revisa la anualidad, el CAT y las comisiones.")] if o["tipo"] == "tarjeta" else
             [("Revisa los costos", "Monto, plazo, CAT y requisitos, en esta página."),
              (f"Solicita en {o.get('sitio_txt') or marca}", f"Registras tus datos en su sitio; {marca} evalúa y decide."),
              ("Lee tu contrato", "Antes de aceptar, revisa el monto, el CAT y el total a pagar.")])
    if form and not alt:
        first = ("Empieza aquí", "Nombre, celular, correo y los datos que pide la empresa para adelantar tu solicitud.") if integ else \
                ("Deja tus datos aquí", "Nombre, celular y correo. Sin CURP ni documentos.")
        steps = [first] + steps[1:]
    flow = "".join(f"<li><h3>{fmt(t)}</h3><p>{fmt(p)}</p></li>" for t, p in steps)
    sources = "".join(source_li(o, x) for x in o["fuentes"] if x.get("url"))
    sub = (f"{fm} es otro producto, de otra empresa: no es {marca}. Sujeto a aprobación de crédito." if alt else None) or o.get("cta_sub") or (
        f"Dejas tus datos aquí y abres tu cuenta en el sitio de {marca}." if cuenta and form else
        f"Empiezas aquí y terminas en el sitio de {marca}. Sujeto a aprobación de crédito." if form else
        f"Te llevamos al sitio de {marca}. Ahí abres tu cuenta." if cuenta else
        f"Te llevamos al sitio de {marca}. Ahí terminas tu solicitud y {marca} decide.")
    disclaimer = ("FinTienda no recibe ni administra tu dinero, y usar el sitio es gratis." if cuenta else
                  "FinTienda no otorga créditos ni cobra por usar el sitio.")
    legal = (f"La apertura y el uso de la cuenta se realizan directamente con {marca} ({emp.get('razon_social', '')}). "
             f"FinTienda no recibe ni administra tu dinero. Este sitio no es el sitio oficial de {marca}." if cuenta else
             f"La solicitud, evaluación y contratación de la tarjeta se realizan directamente con {marca} ({emp.get('razon_social', '')}). "
             f"FinTienda no otorga créditos ni emite tarjetas. Este sitio no es el sitio oficial de {marca}." if o["tipo"] == "tarjeta" else
             f"La solicitud, evaluación y contratación se realizan directamente con {marca} ({emp.get('razon_social', '')}). "
             f"FinTienda no otorga créditos ni recibe pagos de préstamos. Este sitio no es el sitio oficial de {marca}.")
    if alt:
        legal += (f" El formulario y los botones «{cta_txt}» de esta página son para {alt.get('producto') or fm}, de "
                  f"{alt['empresa'].get('razon_social') or fm}: un producto distinto, de otra empresa. {marca} no participa en esa solicitud.")
    legal += " Los datos los publica la empresa y pueden cambiar: revisa los términos y la carátula del contrato antes de aceptar."
    notas = "".join(f"<p>{fmt(n)}</p>" for n in o["notas"])
    hero_cta = (f'href="#solicitud" data-offer="{e(fo["slug"])}" data-cta="hero"' if form else cta_attrs(fo, "hero"))
    sticky_cta = (f'href="#solicitud" data-offer="{e(fo["slug"])}" data-cta="sticky"' if form else cta_attrs(fo, "sticky"))
    box = lead_form(fo, integ, origen=o if alt else None) if form else f"""<h2 id="apply-title">{"Abre tu cuenta en " if fo["tipo"] == "cuenta" else "Solicita en "}{e(fm)}</h2>
        <p class="sub">{e(sub)}</p>
        {"" if alt else f'<ol class="flow flow-sm">{flow}</ol>'}
        <a class="btn" {cta_attrs(fo, "aside")}>{fmt(cta_txt)}</a>"""
    third = ((f"Tus datos van solo a {e(fm)}", "A otra empresa, únicamente si tú nos lo pides.") if integ and form_two(fo, integ) else
             ("Tus datos se quedan en FinTienda", f"No los enviamos a {e(fm)}: en su sitio llenas tu solicitud."))
    aviso = ""
    # two switches in «Настройки сайта»: the line on our clients' own pages (on by default) and on the pages of
    # other brands that lead to a client (off by default, Alex 19.12.2026)
    con_aviso = SETTINGS.get("aviso_comision", False) if alt else (is_client(o) and SETTINGS.get("aviso_comision_clientes", True))
    if con_aviso:
        cuando = "por tu solicitud" if alt else "si solicitas o contratas con ella desde este sitio"
        extra = f" No recibe comisiones de {e(marca)}." if alt else " Eso no cambia los datos que mostramos."
        aviso = (f'<p class="small aviso-com">Publicidad: FinTienda puede recibir una comisión de {e(fm)} {cuando}.{extra} '
                 '<a class="met" href="/como-funciona/">Cómo funciona FinTienda</a>.</p>')
    vs = versus(o, alt) if alt else ""
    rv = reviewer_html()
    cambios = [c for c in (o.get("cambios") or []) if c and c.get("texto")]
    log = ('<h3 class="log-t">Historial de cambios</h3><ul class="log">'
           + "".join(f'<li><time datetime="{e(str(c.get("fecha") or "")[:10])}">{fecha(str(c.get("fecha") or "")[:10])}</time> {fmt(c["texto"])}</li>'
                     for c in sorted(cambios, key=lambda c: str(c.get("fecha") or ""), reverse=True)[:8]) + "</ul>") if cambios else ""
    why_items = [("Gratis para ti", "Solicitar con FinTienda no te cuesta nada."),
                 ("Te acompañamos", "Si tu solicitud se queda a medias, te ayudamos a terminarla."), third]
    why = ('<section aria-labelledby="why-title" id="why-sec"><h2 id="why-title" class="nw">Por qué con FinTienda</h2>'
           '<ul class="trust" id="why" style="grid-template-columns:1fr">'
           + "".join(f'<li><span class="ic">{TRUST_ICONS[i]}</span><div><b>{t}</b><span>{d}</span></div></li>' for i, (t, d) in enumerate(why_items))
           + "</ul></section>") if form else ""
    ops = [x for x in (o.get("opiniones") or []) if x and x.get("texto")]
    reviews = ""
    if ops:
        figs = "".join(
            f'<figure><div class="stars" aria-label="{int(num(x.get("estrellas")) or 5)} de 5 estrellas">{"★" * int(num(x.get("estrellas")) or 5)}</div>'
            f'<blockquote>“{fmt(x["texto"])}”</blockquote><figcaption>{fmt(x.get("autor"))}</figcaption></figure>' for x in ops)
        reviews = (f'<section aria-labelledby="op-title"><h2 id="op-title">Lo que dicen clientes de {e(marca)}</h2><div class="reviews">{figs}</div>'
                   + (f'<p class="src">{fmt(o["opiniones_fuente"])}</p>' if o.get("opiniones_fuente") else "") + "</section>")
    sin_costos = any("publica" in str(c.get("dd") or "").lower() and str(c.get("dd") or "").lower().startswith("no ") for c in (o["costos"] or []))
    costs_link = (f"Ver el sitio de {e(marca)}" if sin_costos else f'Consulta todas las comisiones en {e(o.get("sitio_txt") or marca)}')
    costs = (f'<section aria-labelledby="costos"><h2 id="costos">Cuánto cuesta</h2>{facts(o["costos"], "costs")}'
             f'<a class="more" href="{e(o["sitio"])}"{salida} target="_blank" rel="nofollow noopener">{costs_link}</a></section>'
             if o["costos"] else "")
    how = ("Cómo abrirla" if cuenta else "Cómo solicitarla" if o["tipo"] == "tarjeta" else "Cómo solicitarlo")
    prod = o.get("producto") or marca
    como = (f'<section aria-labelledby="como"><h2 id="como">Cómo solicitar {fmt(prod)}</h2><p class="src">{fmt(prod)} se solicita directamente con '
            f'{e(marca)}, en <a href="{go_of(o)}"{salida} rel="noopener">{e(o.get("sitio_txt") or marca)}</a>. FinTienda no tramita este producto.</p>'
            f'<ol class="flow">{flow}</ol></section>' if alt else
            f'<section aria-labelledby="como"><h2 id="como">{how}</h2><ol class="flow">{flow}</ol></section>' if form else "")
    exit_panel = (f"""<div class="salida" id="salida" hidden role="dialog" aria-labelledby="salida-t">
    <button class="salida-x" type="button" id="salida-x" aria-label="Cerrar">×</button>
    <p id="salida-t"><b>Antes de irte:</b> {fmt(alt.get("producto") or fm)} se solicita aquí, en línea. Es otro producto, de otra empresa: no es {e(marca)}.</p>
    <a class="btn" href="#solicitud" data-offer="{e(fo["slug"])}" data-cta="salida">{fmt(cta_txt)}</a>
    <a class="linkbtn" id="salida-go" href="{e(o["sitio"])}" rel="nofollow noopener">Continuar a {e(o.get("sitio_txt") or marca)}</a>
  </div>""" if alt and form else "")
    main = f"""<main class="wrap" data-producto="{e(fo['slug'])}" data-go="{go_of(fo)}" data-marca="{e(fm)}" data-ab="{1 if mode == 'ab' else 0}"{f' data-origen="{e(o["slug"])}"' if alt else ''}>
  <nav class="crumbs" aria-label="Ruta"><a href="/">Inicio</a><span aria-hidden="true">/</span><a href="{hub_crumb(o["tipo"])[1]}">{e(hub_crumb(o["tipo"])[0])}</a><span aria-hidden="true">/</span><span aria-current="page">{e(marca)}</span></nav>
  <div class="offer-layout">
    <section class="o-hero" aria-labelledby="h1">
      {f'<span class="tag">{fmt(o["etiqueta"])}</span>' if o.get("etiqueta") else ""}
      <h1 id="h1">{fmt(o["h1"])}</h1>
      <p class="lead" id="lead">{fmt(o["lead"])}</p>
      <div class="o-card{'' if o.get('imagen') else ' o-card-mono'}">{card_img}<div><p class="oc-name">{fmt(o.get("producto") or marca)}</p><p class="oc-issuer">{issuer_logo}{fmt(o.get("emisor_linea") or emp.get("razon_social"))}</p></div></div>
      {facts(o["datos"][:4])}
      {vs}
      {ticks(o["requisitos"][:3], "elig o-elig", (f"Para solicitar {marca}" if alt else "Para solicitarla" if o["tipo"] == "tarjeta" else "Para solicitarlo"), visible=bool(alt)) if o["requisitos"] else ""}
      <a class="btn" {hero_cta} id="hero-cta">{fmt(cta_txt)}</a>
      <p class="btn-sub">{e(sub)}</p>
      {f'<p class="oc-legal">{e(fm)}: {fmt(alt["leyenda"])}</p>' if alt and alt.get("leyenda") else ""}
      {f'<p class="oc-legal">{f"{e(marca)}: " if alt else ""}{fmt(o["leyenda"])}</p>' if o.get("leyenda") else ""}
    </section>
    <aside class="apply" id="solicitud" aria-labelledby="apply-title">
      <div class="formbox">
        {box}
        <p class="small">{e(disclaimer)}</p>
        {aviso}
      </div>
    </aside>
    <div class="o-details">
      {why}
      {f'<section aria-labelledby="pc-title"><h2 id="pc-title">Lo bueno y lo que debes considerar</h2><p class="src">Información publicada por {e(marca)} en <a href="{e(o["sitio"])}" rel="nofollow noopener">{e(o.get("sitio_txt") or o["sitio"])}</a>, revisada el <time datetime="{e(rev)}">{fecha(rev)}</time>.</p>{pros_cons(o)}</section>' if pros_cons(o) else ""}
      {costs}
      {f'<section aria-labelledby="requisitos"><h2 id="requisitos">Lo que necesitas</h2>{ticks(o["requisitos"], "req")}</section>' if o["requisitos"] else ""}
      {como}
      {reviews}
      <section aria-labelledby="quien"><h2 id="quien">{"Quién ofrece la cuenta" if cuenta else "Quién presta" if o["tipo"] == "prestamo" else "Quién emite la tarjeta"}</h2><dl class="costs who">{who}</dl></section>
      {f'<section id="preguntas" aria-labelledby="faq-title"><h2 id="faq-title">Preguntas frecuentes</h2><div class="faq">{faq_html(o["faq"])}</div></section>' if o["faq"] else ""}
      {f'<section aria-labelledby="fuentes-t"><h2 id="fuentes-t">Fuentes</h2><p class="src">{fmt(o["fuentes_nota"]) if o.get("fuentes_nota") else f'Revisadas el <time datetime="{e(rev)}">{fecha(rev)}</time>.'}{f" {rv}." if rv else ""} Así revisamos cada ficha: <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p><ul class="sources">{sources}</ul>{log}{SRC_CSS}</section>' if sources else ""}
      {REL_MARK}
    </div>
  </div>
  <aside class="legal-notes" aria-label="Notas legales de {e(marca)}">
    {notas}{f"<p>{fmt(o['leyenda'])}</p>" if o.get("leyenda") and not notas else ""}
    <p>{e(legal)}</p>
  </aside>
  <div class="sticky" id="sticky" aria-hidden="true">
    <a class="btn" {sticky_cta} tabindex="-1">{fmt(cta_txt)}</a>
    {f'<small>{fmt(fo["leyenda_corta"])}</small>' if fo.get("leyenda_corta") else ""}
  </div>
  {exit_panel}
</main>"""
    ld = [ORG, WEBSITE,
          {"@type": "WebPage", "@id": url, "url": url, "name": plain(re.sub(r"\s*·\s*FinTienda$", "", o["titulo"])),
           "description": plain(o["descripcion"]), "inLanguage": "es-MX", "isPartOf": {"@id": f"{SITE}/#website"},
           "about": {"@id": url + "#producto"}, "dateModified": rev,
           **({"reviewedBy": {"@type": "Person", "name": reviewer()["nombre"], **({"jobTitle": reviewer()["credencial"]} if reviewer().get("credencial") else {}),
                              **({"url": reviewer()["url"]} if str(reviewer().get("url") or "").startswith("http") else {})}} if reviewer() else {})},
          crumbs_ld([("Inicio", "/"), hub_crumb(o["tipo"]), (marca, f"/emisores/{o['slug']}/")]),
          product_ld(o, url)]
    if o["faq"]:
        ld.append(faq_ld(url, o["faq"]))
    robots = "index, follow, max-image-preview:large, max-snippet:-1" if o.get("indexar") else "noindex, follow"
    variantes = {str(v["clave"]).strip().lower(): {"h1": fmt(v["h1"]), "lead": fmt(v.get("lead") or "")}
                 for v in (o.get("variantes") or []) if v and v.get("clave") and v.get("h1")}
    ganchos = {k: fmt(v) for k, v in ((alt.get("gancho") or {}) if alt else {}).items() if v}
    script = ((("window.FT_VARIANTES = " + json.dumps(variantes, ensure_ascii=False).replace("</", "<\\/") + ";\n") if variantes else "")
              + (("window.FT_GANCHOS = " + json.dumps(ganchos, ensure_ascii=False).replace("</", "<\\/") + ";\n") if ganchos else "") + PAGE_JS)
    page(f"/emisores/{o['slug']}/", o["titulo"], o["descripcion"], main, robots, ld, nav=NAV[o["tipo"]],
         own_faq=bool(o["faq"]), script=script, og_image=o.get("imagen_og") or "")
    for label, val, lim in (("titulo", o["titulo"], 70), ("descripcion", o["descripcion"], 165)):
        if len(val) > lim:
            warn(f"{o['slug']}: {label} длиннее {lim} символов ({len(val)}) — Google обрежет")


def versus(o: dict, alt: dict) -> str:
    """On the page of a company that is not a client: the client's product, named as another option, with one
    question that changes the argument, the figures both cards publish under the same name, and a link to its page."""
    g = alt.get("gancho") or {}
    da = {x["dt"]: x for x in alt["datos"]}
    rows = "".join(f'<tr><th scope="row">{fmt(x["dt"])}</th><td>{fmt(x["dd"])}</td><td>{fmt(da[x["dt"]]["dd"])}</td></tr>'
                   for x in o["datos"] if x["dt"] in da)
    table = (f'<table class="vs"><thead><tr><td></td><th scope="col">{e(o["marca"])}</th><th scope="col">{e(alt["marca"])}</th></tr></thead>'
             f'<tbody>{rows}</tbody></table>') if rows else ""
    quiz = ("""<div class="vs-q" role="group" aria-labelledby="vs-q-t"><p id="vs-q-t">¿Ya tienes historial de crédito?</p>
        <div class="chips"><button type="button" class="chip" data-quiz="historial" data-v="si">Sí</button><button type="button" class="chip" data-quiz="historial" data-v="no">No</button><button type="button" class="chip" data-quiz="historial" data-v="nose">No sé</button></div></div>"""
            if g.get("sin_historial") and g.get("con_historial") else "")
    name = alt.get("producto") or alt["marca"]
    return f"""<section class="versus" aria-labelledby="vs-t">
        <h2 id="vs-t">Otra opción: {fmt(name)}</h2>
        {quiz}
        <p class="vs-gancho" id="gancho" aria-live="polite">{fmt(g.get("general") or alt["lead"])}</p>
        {table}
        <a class="more" href="{href_of(alt)}" data-offer="{e(alt["slug"])}" data-cta="versus">Ver todos los datos de {e(alt["marca"])}</a>
      </section>"""


# ─── card finder: /tarjetas/cual-me-conviene/ ─────────────────────────────────────────────────
FINDER = "/tarjetas/cual-me-conviene/"
TAGS = {"sin_historial": "No pide historial crediticio", "sin_comprobante": "Sin comprobante de ingresos",
        "sin_anualidad": "Sin anualidad", "cashback": "Con cashback", "msi": "Meses sin intereses"}
FINDER_JS = """(function () {
  var D = window.FT_FINDER || { cards: [], tags: {} }, A = {}, go = document.getElementById("finder-go"), res = document.getElementById("finder-res");
  function track(ev, extra) { var o = { event: ev }; for (var k in extra || {}) o[k] = extra[k]; (window.dataLayer = window.dataLayer || []).push(o); }
  function has(c, t) { return c.tags.indexOf(t) >= 0; }
  function esc(x) { return String(x).replace(/[&<>"]/g, function (ch) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[ch]; }); }
  document.querySelectorAll("[data-q]").forEach(function (b) {
    b.addEventListener("click", function () {
      var k = b.getAttribute("data-q"); A[k] = b.getAttribute("data-v");
      document.querySelectorAll('[data-q="' + k + '"]').forEach(function (x) { x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
      go.disabled = !(A.historial && A.ingresos && A.prioridad);
    });
  });
  function score(c) {
    var s = 0, why = [], T = D.tags, p = A.prioridad === "empezar" ? "sin_historial" : A.prioridad;
    if (A.historial !== "si") { if (has(c, "sin_historial")) { s += 3; why.push(T.sin_historial); } else s -= 1; }
    if (A.ingresos === "no") { if (has(c, "sin_comprobante")) { s += 2; why.push(T.sin_comprobante); } else s -= 1; }
    if (has(c, p)) { s += 2; if (why.indexOf(T[p]) < 0) why.push(T[p]); }
    c.tags.forEach(function (t) { if (why.indexOf(T[t]) < 0 && why.length < 4) why.push(T[t]); });
    return { c: c, s: s, why: why };
  }
  go.addEventListener("click", function () {
    try { sessionStorage.setItem("ft_perfil", JSON.stringify(A)); } catch (e) {}
    var list = D.cards.map(score).sort(function (a, b) { return b.s - a.s || (b.c.cliente - a.c.cliente) || a.c.n - b.c.n; }).slice(0, 3);
    var note = A.historial === "atrasos" ? '<p class="src">Con atrasos en tu historial, cada empresa revisa tu caso y decide. Ninguna tarjeta garantiza la aprobación.</p>' : "";
    res.innerHTML = '<h2>Tus opciones</h2>' + note + list.map(function (x, i) {
      var c = x.c;
      return '<article class="fres">' + (c.logo ? '<img class="brand-logo" src="' + esc(c.logo) + '" alt="" width="44" height="44" loading="lazy">' : "") +
        '<div><h3>' + esc(c.producto) + '</h3><p class="src">' + c.datos.map(function (d) { return esc(d[0]) + ": <b>" + esc(d[1]) + "</b>"; }).join(" · ") + '</p>' +
        '<ul class="req">' + x.why.map(function (w) { return "<li>" + D.check + "<span>" + esc(w) + "</span></li>"; }).join("") + '</ul>' +
        (A.historial !== "si" && !has(c, "sin_historial") ? '<p class="src">Puede pedir historial: revisa sus requisitos.</p>' : "") +
        '<a class="' + (i === 0 ? "btn" : "more") + '" href="' + esc(c.href) + '" data-offer="' + esc(c.slug) + '" data-cta="finder">' + (i === 0 ? "Ver y solicitar" : "Ver " + esc(c.marca)) + '</a>' +
        (c.leyenda ? '<p class="oc-legal">' + esc(c.leyenda) + '</p>' : "") + '</div></article>';
    }).join("");
    track("finder_result", { historial: A.historial, ingresos: A.ingresos, prioridad: A.prioridad, primero: list[0] ? list[0].c.slug : "" });
    res.scrollIntoView({ behavior: "smooth", block: "start" });
  });
})();"""


def finder_page(entries: list[dict]) -> bool:
    """«¿Qué tarjeta me conviene?»: three questions → the cards of the catalog that fit, from the «Кому подходит» marks
    of each card. With the same score, companies we work with go first (the page says so)."""
    cards = [o for o in entries if o["publicar"] and o["tipo"] == "tarjeta"]
    out = PUB / FINDER.strip("/")
    if len(cards) < 3 or not any(o.get("para_quien") for o in cards):
        shutil.rmtree(out, ignore_errors=True)
        return False
    data = {"tags": TAGS, "check": CHECK, "cards": [
        {"n": i, "slug": o["slug"], "marca": o["marca"], "producto": plain(o.get("producto") or o["marca"]), "href": href_of(o), "logo": o.get("logo") or "",
         "tags": [t for t in (o.get("para_quien") or []) if t in TAGS], "cliente": 1 if is_client(o) else 0,
         "datos": [[plain(d["dt"]), plain(d["dd"])] for d in o["datos"][:3]], "leyenda": plain(o.get("leyenda_corta") or "")} for i, o in enumerate(cards)]}
    q = lambda key, opts: "".join(f'<button type="button" class="chip" data-q="{key}" data-v="{v}" aria-pressed="false">{t}</button>' for v, t in opts)  # noqa: E731
    rows = "".join(
        f'<tr><th scope="row"><a href="{href_of(o)}">{fmt(o.get("producto") or o["marca"])}</a></th>'
        + "".join(f'<td>{"Sí" if t in (o.get("para_quien") or []) else "—"}</td>' for t in TAGS) + "</tr>" for o in cards)
    url = SITE + FINDER
    title, desc = "¿Qué tarjeta de crédito me conviene? Responde 3 preguntas · FinTienda", \
        "Responde 3 preguntas (historial, ingresos y qué te importa más) y ve qué tarjetas de crédito del catálogo encajan contigo, con su CAT y costos."
    main = f"""<main>
  <section class="page-hero">
    <div class="wrap">
      <nav class="crumbs" aria-label="Ruta"><a href="/">Inicio</a><span aria-hidden="true">/</span>{crumb_mid("tarjeta")}<span aria-current="page">¿Qué tarjeta me conviene?</span></nav>
      <h1>¿Qué tarjeta de crédito me conviene?</h1>
      <p class="lead">Responde 3 preguntas y te mostramos las tarjetas del catálogo que mejor encajan contigo, con su CAT y sus costos. Para ver el resultado no pedimos tus datos.</p>
    </div>
  </section>
  <hr class="divider">
  <section class="sec">
    <div class="wrap"><div class="finder" id="finder">
      <div class="fq" role="group" aria-labelledby="fq1"><h2 id="fq1">1. ¿Tienes historial de crédito?</h2><div class="chips">{q("historial", [("no", "No, sería mi primer crédito"), ("si", "Sí, sin atrasos"), ("atrasos", "Sí, con atrasos")])}</div></div>
      <div class="fq" role="group" aria-labelledby="fq2"><h2 id="fq2">2. ¿Puedes comprobar ingresos?</h2><div class="chips">{q("ingresos", [("si", "Sí"), ("no", "No")])}</div></div>
      <div class="fq" role="group" aria-labelledby="fq3"><h2 id="fq3">3. ¿Qué te importa más?</h2><div class="chips">{q("prioridad", [("empezar", "Empezar mi historial"), ("sin_anualidad", "No pagar anualidad"), ("cashback", "Cashback"), ("msi", "Meses sin intereses")])}</div></div>
      <button class="btn" type="button" id="finder-go" disabled>Ver mis opciones</button>
      <div class="fres-list" id="finder-res" aria-live="polite"></div>
      <p class="src">El resultado sale de lo que publica cada empresa y de tus respuestas. Con el mismo puntaje, mostramos primero las empresas con las que trabajamos: <a href="/como-funciona/">cómo funciona FinTienda</a>. FinTienda no aprueba solicitudes; cada empresa evalúa y decide.</p>
    </div></div>
  </section>
  <section class="sec white">
    <div class="wrap">
      <h2>Qué ofrece cada tarjeta del catálogo</h2>
      <p class="src">Según lo que publica cada empresa en su sitio. «—» significa que la empresa no lo ofrece o no lo publica. Revisa la ficha de cada tarjeta para ver su CAT, comisiones y fuentes.</p>
      <div class="tablewrap"><table class="vs vs-wide"><thead><tr><td></td>{"".join(f'<th scope="col">{t}</th>' for t in TAGS.values())}</tr></thead><tbody>{rows}</tbody></table></div>
      {selection_links()}
    </div>
  </section>
</main>"""
    ld = [ORG, WEBSITE,
          {"@type": "WebPage", "@id": url, "url": url, "name": "¿Qué tarjeta de crédito me conviene?", "description": desc, "inLanguage": "es-MX",
           "isPartOf": {"@id": f"{SITE}/#website"}, "dateModified": max(revisado(o) for o in cards)},
          crumbs_ld([("Inicio", "/")] + crumb_mid_ld("tarjeta") + [("¿Qué tarjeta me conviene?", FINDER)]),
          {"@type": "ItemList", "name": "Tarjetas de crédito del catálogo de FinTienda", "numberOfItems": len(cards),
           "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": plain(o.get("producto") or o["marca"]), "url": SITE + href_of(o)} for i, o in enumerate(cards)]}]
    script = "window.FT_FINDER = " + json.dumps(data, ensure_ascii=False).replace("</", "<\\/") + ";\n" + FINDER_JS
    page(FINDER, title, desc, main, "index, follow, max-image-preview:large, max-snippet:-1", ld, nav="tarjetas", script=script)
    return True


def finder_teaser() -> str:
    return f"""<section class="sec" id="cual" aria-labelledby="cual-t">
    <div class="wrap"><div class="teaser"><div><h2 id="cual-t">¿No sabes cuál elegir?</h2><p>Responde 3 preguntas y ve qué tarjetas encajan contigo.</p></div>
      <a class="btn" href="{FINDER}">Encontrar mi tarjeta</a></div></div>
  </section>"""


def foot_links() -> None:
    """«Cómo funciona FinTienda» in the footer of every page. Safe to run on every build."""
    after, link = '<a href="/metodologia/">Cómo revisamos los datos</a>', '<a href="/como-funciona/">Cómo funciona FinTienda</a>'
    on = (PUB / "como-funciona" / "index.html").exists()
    for f in PUB.rglob("*.html"):
        if "admin" in f.parts:
            continue
        s0 = f.read_text(encoding="utf-8")
        s1 = s0.replace(link, "")
        if on:
            s1 = s1.replace(after, after + link)
        if s1 != s0:
            f.write_text(s1, encoding="utf-8")


# ─── catalog on the home page ─────────────────────────────────────────────────
def big_card(o: dict) -> str:
    emp = o["empresa"]
    img = (f'<img src="{e(o["imagen"])}" alt="{e(o.get("producto") or o["marca"])}" width="709" height="500" loading="lazy">'
           if o.get("imagen") else mark(o, True))
    logo = (f'<img class="brand-logo brand-logo-xs" src="{e(o["logo"])}" alt="" width="24" height="24" loading="lazy">'
            if o.get("logo") and o.get("imagen") else "")
    link = (f'href="{href_of(o)}" data-offer="{e(o["slug"])}" data-cta="home_card"')
    sub = (o.get("cta_sub") if o["pagina"] else "") or f"Empiezas en FinTienda y terminas en el sitio de {o['marca']}. Sujeto a aprobación de crédito."
    return f"""<article class="oc" aria-labelledby="t-{e(o['slug'])}">
          <div class="oc-top">
            {f'<span class="tag">{fmt(o["etiqueta"])}</span>' if o.get("etiqueta") else "<span></span>"}
            <span class="upd">Información verificada con <a href="{e(o['sitio'])}" rel="nofollow noopener">{e(o.get('sitio_txt') or o['sitio'])}</a></span>
          </div>
          <div class="oc-body">
            <div class="oc-head">
              {img}
              <div>
                <h3 class="oc-name" id="t-{e(o['slug'])}">{fmt(o.get('producto') or o['marca'])}</h3>
                <p class="oc-issuer">{logo}{fmt(o.get('emisor_linea') or emp.get('razon_social'))}</p>
              </div>
            </div>
            {facts(o['datos'][:4])}
            <div class="oc-side">
              {ticks(o['requisitos'][:3], 'elig', 'Para solicitarla') if o['requisitos'] else ''}
              <a class="btn" {link}>{fmt(o['cta']) if o['pagina'] else VER[o['tipo']]}</a>
              <p class="btn-sub">{fmt(sub)}</p>
            </div>
            {pros_cons(o)}
          </div>
          {f'<p class="oc-legal">{fmt(o["leyenda"])}</p>' if o.get('leyenda') else ''}
        </article>"""


def small_card(o: dict) -> str:
    emp = o["empresa"]
    return f"""<article class="oc oc-sm" aria-labelledby="t-{e(o['slug'])}">
          <div class="oc-top">
            {f'<span class="tag">{fmt(o["etiqueta"])}</span>' if o.get("etiqueta") else "<span></span>"}
            <span class="upd">Datos de <a href="{e(o['sitio'])}" rel="nofollow noopener">{e(o.get('sitio_txt') or o['sitio'])}</a></span>
          </div>
          <div class="sm-head">{mark(o)}<div><h3 class="oc-name" id="t-{e(o['slug'])}"><a href="{href_of(o)}">{fmt(o.get('producto') or o['marca']) if o['tipo'] == 'tarjeta' else e(o['marca'])}</a></h3><p class="oc-issuer">{fmt(emp.get('razon_social'))}</p></div></div>
          {facts(o['datos'][:3], 'facts facts-3')}
          <div class="sm-cta"><a class="btn" href="{href_of(o)}" data-offer="{e(o['slug'])}" data-cta="home">{VER[o['tipo']]}</a></div>
          {f'<p class="oc-legal">{fmt(o.get("leyenda_corta") or o.get("leyenda"))}</p>' if (o.get('leyenda_corta') or o.get('leyenda')) else ''}
        </article>"""


COUNT = {"tarjeta": ("tarjeta", "tarjetas"), "prestamo": ("préstamo", "préstamos"), "cuenta": ("cuenta", "cuentas")}


def catalog(entries: list[dict], po: dict) -> str:
    blocks, bg = [], ["sec", "sec white"]
    for i, (tipo, sid) in enumerate((("tarjeta", "tarjetas"), ("prestamo", "prestamos"), ("cuenta", "cuentas"))):
        items = [o for o in entries if o["publicar"] and o["tipo"] == tipo]
        if not items:
            continue
        one, many = COUNT[tipo]
        n = len(items)
        last = max(revisado(o) for o in items)
        title = po.get(f"{sid}_titulo") or {"tarjetas": "Tarjetas de crédito", "prestamos": "Préstamos en línea", "cuentas": "Cuentas digitales"}[sid]
        note = po.get(f"{sid}_nota") or ""
        # cards we work with (Sync tracking or our own page) get the big card; other cards a small one, in a 2-column grid
        bigs = [o for o in items if tipo == "tarjeta" and (o.get("tracking_url") or o.get("pagina") or integration(o["slug"]))]
        smalls = [o for o in items if o not in bigs]
        grid = "".join([
            f'<div class="offers">\n        ' + "\n        ".join(big_card(o) for o in bigs) + "\n      </div>" if bigs else "",
            f'<div class="offers offers-2{" offers-more" if bigs else ""}">\n        ' + "\n        ".join(small_card(o) for o in smalls) + "\n      </div>" if smalls else ""])
        legal = "".join(f'<aside class="legal-notes" aria-label="Notas legales de {e(o.get("producto") or o["marca"])}">'
                        + "".join(f"<p>{fmt(n_)}</p>" for n_ in o["notas"]) + "</aside>" for o in items if o["notas"])
        cls = bg[len(blocks) % 2]
        blocks.append(f"""<section class="{cls}" id="{sid}" aria-labelledby="{sid}-title">
    <div class="wrap">
      <div class="list-head">
        <h2 id="{sid}-title">{fmt(title)}</h2>
        <p>{n} {one if n == 1 else many}, actualizado el <time datetime="{e(last)}">{fecha(last)}</time></p>
      </div>
      {f'<p class="list-note">{fmt(note)}</p>' if note else ''}
      {grid}
      {legal}
      {f'<p class="list-note"><a class="more" href="{HUBS[tipo]["url"]}">{e(HUBS[tipo]["todas"])}</a></p>' if tipo in HUBS else ''}
    </div>
  </section>""")
    pronto = [x for x in (po.get("pronto") or []) if x]
    if pronto and blocks:
        blocks[-1] = blocks[-1].replace("\n    </div>\n  </section>", "\n      <p class=\"soon-row\"><b>Pronto en FinTienda:</b> "
                                        + " ".join(f"<span>{fmt(x)}</span>" for x in pronto) + "</p>\n    </div>\n  </section>", 1)
    return "\n  ".join(blocks)


HERO_CSS = ("<style>@media (min-width:860px){.hero-vis img{transform:none}"
            ".hero-vis .tag{position:static;display:inline-block;margin-top:18px;transform:none}}</style>")


def hero(entries: list[dict], po: dict) -> str:
    links = [(sid, po.get(f"{sid}_titulo") or label) for tipo, sid, label in
             (("tarjeta", "tarjetas", "Tarjetas de crédito"), ("prestamo", "prestamos", "Préstamos en línea"), ("cuenta", "cuentas", "Cuentas digitales"))
             if any(o["publicar"] and o["tipo"] == tipo for o in entries)]
    chips = "".join(f'<a class="chip" href="#{sid}">{fmt(t)}</a>' for sid, t in links)
    img = po.get("hero_imagen") or ""
    # The issuer asks for its card straight (no tilt) and for nothing covering its name or the American Express logo:
    # the label sits under the card. Inline because fintienda.css is cached for a year (see SRC_CSS).
    vis = (HERO_CSS + f'<figure class="hero-vis" aria-hidden="true"><img src="{e(img)}" alt="" width="709" height="500">'
           + (f'<span class="tag">{fmt(po.get("hero_etiqueta"))} <small>{fmt(po.get("hero_etiqueta_small"))}</small></span>' if po.get("hero_etiqueta") else "")
           + "</figure>") if img else ""
    return f"""<section class="hero">
  <div class="wrap">
    <div>
      <h1>{fmt(po.get('h1') or 'FinTienda')}</h1>
      <p class="lead">{fmt(po.get('lead'))}</p>
      {f'<p class="note">{fmt(po["nota"])}</p>' if po.get('nota') else ''}
      {f'<div class="find"><p id="find-label">{fmt(po.get("buscar_titulo") or "¿Qué buscas?")}</p><nav class="chips" aria-labelledby="find-label">{chips}</nav></div>' if chips else ''}
    </div>
    {vis}
  </div>
</section>"""


def put(doc: str, name: str, inner: str) -> str:
    a, b = f"<!--cms:{name}-->", f"<!--/cms:{name}-->"
    if a not in doc or b not in doc:
        warn(f"index.html: нет меток {a} — блок «{name}» не обновлён")
        return doc
    i, j = doc.index(a) + len(a), doc.index(b)
    return doc[:i] + "\n" + inner.strip() + "\n" + doc[j:]


def home(entries: list[dict], po: dict) -> None:
    f = PUB / "index.html"
    doc = f.read_text(encoding="utf-8")
    if po:
        doc = put(doc, "hero", hero(entries, po))
        if po.get("seo_titulo"):
            doc = re.sub(r"<title>.*?</title>", f"<title>{e(po['seo_titulo'])}</title>", doc, count=1, flags=re.S)
            og = e(re.sub(r"^FinTienda\s*·\s*", "", po["seo_titulo"]))
            doc = re.sub(r'<meta property="og:title" content="[^"]*">', f'<meta property="og:title" content="{og}">', doc, count=1)
        if po.get("seo_descripcion"):
            for pat in (r'<meta name="description" content="[^"]*">', r'<meta property="og:description" content="[^"]*">'):
                doc = re.sub(pat, lambda m: re.sub(r'content="[^"]*"', f'content="{e(po["seo_descripcion"])}"', m.group(0)), doc, count=1)
        if po.get("faq"):
            doc = put(doc, "faq", faq_html(po["faq"]))
    doc = put(doc, "catalogo", catalog(entries, po))
    if "<!--cms:blog-->" in doc:
        doc = put(doc, "blog", (finder_teaser() if (PUB / FINDER.strip("/") / "index.html").exists() else "") + "\n" + blog_teaser())
    doc = put(doc, "jsonld", home_jsonld(entries, po))
    f.write_text(doc, encoding="utf-8")


def site_cfg(entries: list[dict], po: dict) -> dict:
    """site.json + what the admin changed (home texts, FAQ, catalog) — used for JSON-LD, llms.txt, sitemap."""
    c = json.loads(json.dumps(CFG))
    if po.get("seo_titulo"):
        c["title"] = po["seo_titulo"]
    if po.get("seo_descripcion"):
        c["description"] = po["seo_descripcion"]
    if po.get("faq"):
        c["faq"] = [{"q": plain(x["q"]), "a": plain(x["a"])} for x in po["faq"] if x.get("q") and x.get("a")]
    live = [o for o in entries if o["publicar"]]
    parts = []
    for tipo in ("tarjeta", "prestamo", "cuenta"):
        items = [o for o in live if o["tipo"] == tipo]
        if items:
            parts.append(f"{TIPOS[tipo]}: " + "; ".join(f"{o['marca']} ({plain(o['empresa'].get('razon_social'))})" for o in items))
    if parts:
        c["details"] = "Comparar en FinTienda es gratis. Catálogo actual — " + ". ".join(parts) + "."
    pages = list(c.get("pages") or [])
    # The pages listed in site.json have no date of their own: the text's «actualizado» (admin «Служебные страницы») or,
    # without one, the newest data check. So <lastmod> moves only when something changed: a rebuild alone doesn't touch it,
    # and doesn't send these pages to IndexNow again (indexnow below).
    newest = max([revisado(o) for o in live] or [TODAY])
    for pg in pages:
        if not pg.get("lastmod"):
            md, meta = CONTENT / "paginas" / (pg["url"].strip("/") + ".md"), {}
            if pg["url"].strip("/") and md.is_file():
                try:
                    meta, _ = yaml_frontmatter(md.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    meta = {}
            pg["lastmod"] = str(meta.get("actualizado") or "")[:10] or newest
    known = {p["url"] for p in pages}
    if live and "/emisores/" not in known:
        pages.append({"url": "/emisores/", "title": "Empresas en FinTienda", "section": "Catálogo", "priority": 0.7, "changefreq": "weekly",
                      "description": "Fichas de las empresas del catálogo: costos, requisitos, quién otorga cada producto y su registro.",
                      "lastmod": max(revisado(o) for o in live)})
    for o in live:
        if o["pagina"] or not o.get("indexar"):
            continue
        u = f"/emisores/{o['slug']}/"
        if u not in known:
            pages.append({"url": u, "title": re.sub(r"\s*·\s*FinTienda$", "", o["titulo"]), "description": plain(o["descripcion"]),
                          "section": {"tarjeta": "Tarjetas", "prestamo": "Préstamos", "cuenta": "Cuentas"}[o["tipo"]],
                          "priority": 0.8, "changefreq": "weekly", "lastmod": revisado(o)})
    for x in SELECCIONES:
        if x["index"] and x["url"] not in known:
            pages.append({"url": x["url"], "title": x.get("nombre") or x["h1"], "description": x["desc"], "section": x.get("section") or "Tarjetas",
                          "priority": 0.7, "changefreq": "weekly", "lastmod": x["lastmod"]})
    for x in HUB_PAGES:
        if x["index"] and x["url"] not in known:
            pages.append({"url": x["url"], "title": x["nombre"], "description": x["desc"], "section": x["section"],
                          "priority": 0.8, "changefreq": "weekly", "lastmod": x["lastmod"]})
    c["pages"] = pages
    return c


def home_jsonld(entries: list[dict], po: dict) -> str:
    graph = G.gen_jsonld(site_cfg(entries, po))
    live = [o for o in entries if o["publicar"]]
    if live:
        graph.append({"@type": "ItemList", "@id": f"{SITE}/#catalogo", "name": "Catálogo de FinTienda", "itemListElement": [
            {"@type": "ListItem", "position": i, "url": SITE + href_of(o), "name": plain(o.get("producto") or o["marca"])}
            for i, o in enumerate(live, 1)]})
    return G.jsonld_script(graph)


# ─── selections /tarjetas/<slug>/ ─────────────────────────────────────────────
SELECCIONES: list[dict] = []   # the selections built on this run: {"url", "h1", "desc", "lastmod", "index", "n"}
SEL_MIN = 3                     # with fewer cards the page is thin: it is built with noindex and stays out of sitemap, llms.txt and links
SEL_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CERO = re.compile(r"\$\s?0(?:\.00)?(?:\s?(?:mxn|m\.n\.))?", re.I)
K_ANUALIDAD = ("anualidad", "comisión anual", "comisión por administración")


def _dato(o: dict, *keys: str) -> dict | None:
    """The fact of the card (top facts, then costs) whose label starts with one of the keys; the keys go by priority."""
    facts_ = list(o.get("datos") or []) + list(o.get("costos") or [])
    for k in keys:
        for d in facts_:
            if re.match(re.escape(k) + r"\b", plain(d.get("dt")).lower()):
                return d
    return None


def _juntar(items: list[str], sep: str = ", ") -> str:
    items = [x for x in items if x]
    if len(items) < 2:
        return "".join(items)
    return sep.join(items[:-1]) + (";" if sep.startswith(";") and len(items) > 2 else "") + " y " + items[-1]


def _publi(socios: list[str]) -> str:
    """The commission line of a list that names the companies we work with (hubs, lists of loans, link blocks)."""
    if not socios:
        return ""
    return (f"Publicidad: FinTienda puede recibir una comisión de {_juntar(socios)} si solicitas o contratas con "
            + ("ellas" if len(socios) > 1 else "ella") + " desde este sitio. Eso no cambia los datos que mostramos.")


def loan_selection(c: dict, entries: list[dict]) -> dict | None:
    """A list of the catalog's loans whose public registries we looked up, e.g. /prestamos/confiables/. Nothing here is
    stated by the list itself: the registry text is `empresa.registro` of each card, word for word, the figures are the
    card's own facts, and the dates are those of the card's registry look-ups (sources of the kind «buscador» with a
    capture). Order: by brand name, A to Z — it is not a ranking and the page says so. Texts: content/selecciones.json."""
    slug = c["slug"]

    def consultas(o: dict) -> list[dict]:
        return [x for x in (o.get("fuentes") or []) if es_buscador(x) and x.get("fecha") and any((k or {}).get("src") for k in (x.get("capturas") or []))]
    marcas_cfg = [str(x) for x in (c.get("marcas") or [])]   # the list names its cards; the other conditions stay as a guard
    ok = lambda o: bool(o["publicar"] and o.get("indexar") and not o.get("pagina") and o["tipo"] == "prestamo"  # noqa: E731
                        and plain((o.get("empresa") or {}).get("registro")) and consultas(o))
    loans = [o for o in entries if o["slug"] in marcas_cfg and ok(o)]
    for sl in marcas_cfg:
        if sl not in {o["slug"] for o in loans}:
            warn(f"подборка займов «{slug}»: карточка «{sl}» не вошла (не опубликована, закрыта от поиска или нет поиска в реестре со снимком)")
    if not loans:
        return None
    loans.sort(key=lambda o: plain(o["marca"]).lower())
    path, url = f"/prestamos/{slug}/", f"{SITE}/prestamos/{slug}/"
    n = len(loans)
    indexable = n >= SEL_MIN
    f_reg = lambda o: max(str(x["fecha"])[:10] for x in consultas(o))  # noqa: E731
    fechas = sorted(f_reg(o) for o in loans)
    first, last = fechas[0], fechas[-1]
    desde = str(int(first[8:10])) if first[:7] == last[:7] else fecha(first)
    consultados = f"el {fecha(last)}" if first == last else f"entre el {desde} y el {fecha(last)}"
    lastmod = max([revisado(o) for o in loans] + [last])
    emp = lambda o: o.get("empresa") or {}  # noqa: E731
    marcas = _juntar([plain(o["marca"]) for o in loans])
    n_emp = len({plain(emp(o).get("razon_social")).lower() for o in loans})
    cuantas = (f"{n} marcas de préstamos" if n > 1 else "1 marca de préstamos") + " del catálogo de FinTienda" + (
        f", de {n_emp} empresas" if n_emp > 1 and n_emp != n else "")
    nombre_lista = c.get("nombre_lista") or c["h1"]
    socios = [plain(o["marca"]) for o in loans if is_client(o) or o.get("tracking_url")]
    publi = _publi(socios)

    def celda(d: dict | None, label: bool = False) -> str:
        if not d:
            return "—"
        small = plain(d.get("small"))
        pre = f"{e(plain(d.get('dt')))}: " if label else ""
        return pre + e(plain(d.get("dd"))) + (f"<small>{e(small)}</small>" if small else "")

    def costo(o: dict) -> str:   # the CAT fact of the card; if the card publishes no CAT, also its own cost fact under its own label
        d = _dato(o, "cat")
        otros = [x for x in list(o.get("costos") or []) + list(o.get("datos") or []) if re.match(r"costo\b", plain(x.get("dt")).lower())]
        if not d:
            return celda(otros[0], label=True) if otros else "—"
        if re.match(r"no lo publica", plain(d.get("dd")).lower()):
            x = otros[0] if otros else None
            mensual = " (mensual; no es un CAT ni es comparable con él)" if x and "mensual" in plain(x.get("dt")).lower() else ""
            extra = (f"<small>{e(plain(x.get('dt')))}: {e(plain(x.get('dd')))}" + (f" {e(plain(x.get('small')))}" if plain(x.get("small")) else "") + f"{mensual}</small>") if x else ""
            return "No publica CAT" + (extra or (f"<small>{e(plain(d.get('small')))}</small>" if plain(d.get("small")) else ""))
        return celda(d)

    rows = "".join(
        f'<tr><th scope="row"><span class="sel-n">{mark(o)}<span><a href="{href_of(o)}" data-offer="{e(o["slug"])}" data-cta="seleccion">{e(plain(o["marca"]))}</a>'
        f'<small>{e(plain(emp(o).get("razon_social")))}</small></span></span></th>'
        f'<td>{celda(_dato(o, "monto"))}</td><td>{celda(_dato(o, "plazo"))}</td><td>{costo(o)}</td></tr>'
        f'<tr class="sel-sub"><td colspan="4"><b>Registros públicos:</b> {fmt(emp(o).get("registro"))} '
        f'<a href="{href_of(o)}#fuentes-t">Capturas y fuentes en su ficha</a>.</td></tr>' for o in loans)
    legales = "".join(f"<li>{e(plain(o['marca']))}: {fmt(o.get('leyenda') or o.get('leyenda_corta'))}</li>" for o in loans if o.get("leyenda") or o.get("leyenda_corta"))
    faq = [{"q": x["q"], "a": x["a"]} for x in (c.get("faq") or []) if x.get("q") and x.get("a")]
    faq.insert(0, {"q": c.get("pregunta_faq") or c["pregunta"],
                   "a": f"Consultamos los registros públicos de {cuantas}, {consultados}: {marcas}. "
                        "Lo que mostró cada búsqueda, con su fecha, está en la tabla de esta página; las capturas, en la ficha de cada empresa. "
                        "Una búsqueda sin resultados no prueba que una empresa no esté registrada. La lista incluye solo las empresas que buscamos; en el mercado hay otras."})
    faq.append({"q": "¿FinTienda otorga o aprueba estos préstamos?",
                "a": "No. FinTienda compara lo que publica cada empresa y lo que muestran los registros públicos. La solicitud, la evaluación y el contrato se hacen con la empresa que otorga cada préstamo."})
    rel = [x for x in (c.get("relacionados") or []) if x.get("href") and (PUB / str(x["href"]).strip("/") / "index.html").is_file()]
    rel_html = "".join(f'<li><a href="{e(x["href"])}">{e(x["txt"])}</a></li>' for x in rel)
    regs: dict[str, str] = {}
    for o in loans:
        for x in consultas(o):
            regs.setdefault(str(x["url"]), re.sub(r"\s*\(consulta[^)]*\)\s*$", "", plain(x.get("txt") or x["url"])))
    fuentes = "".join(f'<li><a href="{e(u)}" rel="nofollow noopener">{e(t)}</a>. El enlace abre el buscador, no el resultado: la búsqueda de cada empresa está en su ficha de FinTienda.</li>' for u, t in regs.items())
    fuentes += "".join(
        f'<li><a href="{href_of(o)}">Ficha de {e(plain(o["marca"]))}</a>: registros consultados el <time datetime="{f_reg(o)}">{fecha(f_reg(o))}</time>; '
        f'sitio <a href="{e(o["sitio"])}" rel="nofollow noopener">{e(o.get("sitio_txt") or o["sitio"])}</a>.</li>' for o in loans if o.get("sitio"))
    pasos = "".join(f"<li>{fmt(x)}</li>" for x in (c.get("pasos") or []))
    alertas = "".join(f"<li>{fmt(x)}</li>" for x in (c.get("alertas") or []))
    main = f"""<main>
  <section class="page-hero">
    <div class="wrap">
      <nav class="crumbs" aria-label="Ruta"><a href="/">Inicio</a><span aria-hidden="true">/</span>{crumb_mid("prestamo")}<span aria-current="page">{e(c['h1'])}</span></nav>
      <h1>{e(c['h1'])}</h1>
      <p class="lead">{fmt(c['lead'])}</p>
      <p class="sel-p">{e(f"Revisamos {cuantas}: {marcas}. Consultamos sus registros {consultados}.")} {fmt(c.get('remate') or '')}</p>
    </div>
  </section>
  <hr class="divider">
  <section class="sec">
    <div class="wrap">
      <h2>{e(c['pregunta'])}</h2>
      <p class="sel-p">El texto de «Registros públicos» es el de la ficha de cada empresa; los registros se consultaron {consultados}. Monto, plazo y CAT promedio son los que publica cada empresa. «—» significa que la ficha no registra ese dato.</p>
      <div class="tablewrap"><table class="vs sel"><thead><tr><th scope="col">Marca y empresa</th><th scope="col">Monto</th><th scope="col">Plazo</th><th scope="col">CAT promedio (sin IVA)</th></tr></thead><tbody>{rows}</tbody></table></div>
      {f'<p class="sel-p sel-ad">{e(publi)} <a class="met" href="/como-funciona/">Cómo funciona FinTienda</a>.</p>' if publi else ''}
      {f'<ul class="sel-legal">{legales}</ul>' if legales else ''}
    </div>
  </section>
  <section class="sec white">
    <div class="wrap">
      <h2>¿Cómo ordenamos esta lista?</h2>
      <p class="sel-p">{fmt(c['criterio'])} Las ordenamos por nombre comercial, de la A a la Z.</p>
      <p class="sel-p">Esta lista no es una recomendación ni un ranking de «los mejores», y FinTienda no califica a las empresas: decimos qué mostró cada registro el día en que lo consultamos. «No la encontramos» significa que esa búsqueda, ese día, no dio resultados; no prueba que la empresa no esté registrada. <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p>
      {f'<h2 class="sel-h">{e(c.get("pasos_titulo") or "¿Cómo verificar un préstamo en línea?")}</h2><ol class="sel-list">{pasos}</ol>' if pasos else ''}
      {f'<h2 class="sel-h">{e(c.get("alertas_titulo") or "¿Qué señales son de alerta?")}</h2>' + (f'<p class="sel-p">{fmt(c["alertas_intro"])}</p>' if c.get("alertas_intro") else "") + f'<ul class="sel-list">{alertas}</ul>' if alertas else ''}
    </div>
  </section>
  <section class="sec" id="preguntas">
    <div class="wrap">
      <h2>Preguntas frecuentes</h2>
      <div class="faq">{faq_html(faq)}</div>
      {f'<h2 class="sel-h">Para saber más</h2><ul class="sel-list">{rel_html}</ul>' if rel_html else ''}
    </div>
  </section>
  <section class="sec white">
    <div class="wrap">
      <h2>Fuentes</h2>
      <p class="sel-p">Registros públicos y fichas de cada empresa. Así revisamos cada ficha: <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p>
      <ul class="sel-list sel-src">{fuentes}</ul>
    </div>
  </section>
  <style>{SEL_CSS}{SEL_CSS_PRESTAMOS}</style>
</main>"""
    ld = [ORG, WEBSITE,
          {"@type": "CollectionPage", "@id": url, "url": url, "name": c["h1"], "description": c["descripcion"], "inLanguage": "es-MX",
           "isPartOf": {"@id": f"{SITE}/#website"}, "dateModified": lastmod,
           "mainEntity": {"@type": "ItemList", "name": nombre_lista, "numberOfItems": n, "itemListOrder": "https://schema.org/ItemListUnordered",
                          "itemListElement": [{"@type": "ListItem", "position": i, "name": plain(o.get("producto") or o["marca"]), "url": SITE + href_of(o)} for i, o in enumerate(loans, 1)]}},
          crumbs_ld([("Inicio", "/")] + crumb_mid_ld("prestamo") + [(c["h1"], path)]), faq_ld(url, faq)]
    page(path, c["titulo"], c["descripcion"], main,
         "index, follow, max-image-preview:large, max-snippet:-1" if indexable else "noindex, follow", ld, nav="prestamos", own_faq=True)
    return {"url": path, "h1": c["h1"], "nombre": nombre_lista, "desc": c["descripcion"], "lastmod": lastmod, "index": indexable, "n": n, "section": "Préstamos", "unidad": "займов",
            "slugs": [o["slug"] for o in loans]}


SEL_CSS_PRESTAMOS = ".sel-n small{display:block;font-weight:400;font-size:12.5px;color:var(--gris)}ol.sel-list{margin-left:22px}"


def selection_pages(entries: list[dict]) -> None:
    """Lists of the catalog by one «Кому подходит» mark, e.g. /tarjetas/sin-anualidad/. Every figure comes from the
    published cards; the texts of each list live in content/selecciones.json. Order: CAT promedio from low to high,
    and with the same CAT the companies we work with go first (the page says so and names the case)."""
    SELECCIONES.clear()
    f = CONTENT / "selecciones.json"
    cfg = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else []
    if isinstance(cfg, dict):   # the admin edits a file with an object root: {"listas": [...]}
        cfg = cfg.get("listas") or []
    keep = set()
    keep_prestamos = set()
    finder_slug = FINDER.strip("/").split("/")[-1]
    for c in cfg:
        slug, tag = str(c.get("slug") or ""), c.get("tag")
        if not c.get("publicar"):
            continue
        if c.get("tipo") == "prestamo":   # a list of loans: its own page under /prestamos/
            if not SEL_SLUG.fullmatch(slug) or not all(c.get(k) for k in ("h1", "titulo", "descripcion", "lead", "pregunta", "criterio")):
                warn(f"подборка займов «{slug}»: неверный адрес или не хватает текстов — не собрана")
                continue
            made = loan_selection(c, entries)
            if made:
                keep_prestamos.add(slug)
                SELECCIONES.append(made)
            continue
        if not SEL_SLUG.fullmatch(slug) or slug == finder_slug or tag not in TAGS:
            warn(f"подборка «{slug}»: неверный адрес или отметка — не собрана")
            continue
        cero = [str(k).lower() for k in (c.get("dato_cero") or [])]   # also the cards whose fact with one of these labels is $0, even without the mark

        def es_cero(o: dict) -> bool:
            d = next((x for x in list(o.get("datos") or []) + list(o.get("costos") or []) if plain(x.get("dt")).lower() in cero), None)   # exact label only
            return bool(d) and bool(CERO.fullmatch(plain(d.get("dd")).strip()))
        cards = [o for o in entries if o["publicar"] and o["tipo"] == "tarjeta" and (tag in (o.get("para_quien") or []) or es_cero(o))]
        if not cards:
            continue
        # «lista» on a card (optional): the CAT the lists show and order by when the lowest CAT of the brand belongs to a
        # secured version (Banregio: Acceso Gold 24.0% with a blocked balance) — the list then compares unsecured cards
        lst = lambda o: (o.get("lista") or {}) if num((o.get("lista") or {}).get("cat")) is not None else {}  # noqa: E731
        cat = lambda o: num(lst(o).get("cat")) if lst(o) else num((o.get("schema") or {}).get("cat_min"))  # noqa: E731
        cards.sort(key=lambda o: (cat(o) is None, cat(o) or 0, 0 if is_client(o) else 1, num(o.get("orden")) or 0))
        path, url = f"/tarjetas/{slug}/", f"{SITE}/tarjetas/{slug}/"
        keep.add(slug)
        fechas = sorted(revisado(o) for o in cards)
        first, last = fechas[0], fechas[-1]
        desde = str(int(first[8:10])) if first[:7] == last[:7] else fecha(first)   # same month: «entre el 10 y el 17 de diciembre de 2026»
        revisadas = f"revisadas el {fecha(last)}" if first == last else f"revisadas entre el {desde} y el {fecha(last)}"
        n = len(cards)
        indexable = n >= SEL_MIN
        nombre = lambda o: plain(o.get("producto") or o["marca"])  # noqa: E731
        corto = lambda o: re.sub(r"^Tarjeta (?:de [Cc]rédito )?", "", nombre(o))  # noqa: E731
        con_cat = [o for o in cards if cat(o) is not None]
        d_cat = lambda o: ({"dd": lst(o).get("cat_txt") or f"{cat(o)}%", "small": lst(o).get("cat_small") or ""} if lst(o) else _dato(o, "cat") or {})  # noqa: E731
        cat_txt = lambda o: f"{cat(o)}%" if lst(o) else plain(d_cat(o).get("dd") or f"{cat(o)}%")  # noqa: E731  — one figure, for sentences
        legal = lambda o: (o.get("leyenda_corta") if re.search(r"20\d\d", str(o.get("leyenda_corta") or "")) else "") \
            or o.get("leyenda") or o.get("leyenda_corta") or ""  # noqa: E731  — the short line only if it carries its date
        for o in cards:   # the list must not say more than the card does
            if cat(o) is not None and not lst(o) and num(re.sub(r"[^\d.]", "", cat_txt(o))) != cat(o):
                warn(f"подборка «{slug}»: у {o['slug']} CAT в фактах ({cat_txt(o)}) не равен schema.cat_min ({cat(o)})")
            if cat(o) is not None and not legal(o):
                warn(f"подборка «{slug}»: у {o['slug']} показан CAT, но нет leyenda")
            if cero and tag in (o.get("para_quien") or []) and not es_cero(o):
                warn(f"подборка «{slug}»: у {o['slug']} отметка есть, но в фактах не $0 — проверить карточку")
        sin_iva = all("sin iva" in (plain(d_cat(o).get("small")) + " " + plain(legal(o))).lower() for o in con_cat)
        iva = " sin IVA" if sin_iva else ""

        def condicion(o: dict) -> str:
            small = plain((_dato(o, *K_ANUALIDAD) or {}).get("small"))
            return small if tag == "sin_anualidad" and small.lower().startswith(("con ", "si ")) else ""
        cond = [o for o in cards if condicion(o)]
        rango = ""
        if len(con_cat) >= 2:
            rango = f" Su CAT promedio informativo va de {cat_txt(con_cat[0])} a {cat_txt(con_cat[-1])}{iva}, según lo que publica cada emisor."
        elif con_cat:
            rango = f" Su CAT promedio informativo es de {cat_txt(con_cat[0])}{iva}, según su emisor."
        hay = f"hay {n} tarjetas de crédito" if n > 1 else "hay una tarjeta de crédito"
        que = (c.get("que_cond") if cond else "") or c["que"]
        lista = _juntar([corto(o) + (f" ({condicion(o)})" if condicion(o) else "") for o in cards])
        lead = f"En el catálogo de FinTienda {hay} {que}: {lista}."
        lead2 = f"{rango} {c.get('remate') or ''}".strip()
        socios = [o["marca"] for o in cards if is_client(o)]
        publi = f"Publicidad: FinTienda puede recibir una comisión de {_juntar(socios)} por tu solicitud." if socios else ""

        def celda(d: dict | None) -> str:
            if not d:
                return "—"
            small = plain(d.get("small"))
            return e(plain(d.get("dd"))) + (f"<small>{e(small)}</small>" if small else "")

        def considerar(o: dict) -> str:
            for x in o.get("considerar") or []:
                if not plain(x).lower().startswith("cat promedio"):
                    return fmt(x)
            return "—"

        rows = "".join(
            f'<tr><th scope="row"><span class="sel-n">{mark(o)}<a href="{href_of(o)}" data-offer="{e(o["slug"])}" data-cta="seleccion">{e(nombre(o))}</a></span></th>'
            f'<td>{celda(_dato(o, *K_ANUALIDAD))}</td><td>{celda(d_cat(o)) if cat(o) is not None else "—"}</td></tr>'
            f'<tr class="sel-sub"><td colspan="3"><b>A considerar:</b> {considerar(o)}</td></tr>' for o in cards)
        legales = "".join(f"<li>{e(corto(o))}: {fmt(legal(o))}</li>" for o in cards if legal(o))
        apertura = []
        for o in cards:
            d = _dato(o, "comisión de apertura", "comisión por apertura", "apertura")
            if d and plain(d.get("dd")) and not CERO.fullmatch(plain(d.get("dd")).strip()) and plain(d.get("dd")).lower() not in ("no", "sin costo", "sin comisión", "na"):
                apertura.append(f"{corto(o)}, {plain(d.get('dd'))}" + (f" ({plain(d.get('small'))})" if plain(d.get("small")) else ""))
        revisar = list(c.get("revisar") or [])
        if apertura:
            revisar.insert(0, "La comisión por apertura. Entre las tarjetas de esta lista la " + ("publican: " if len(apertura) > 1 else "publica: ")
                           + _juntar(apertura, "; ") + ". Si la ficha de otra tarjeta no la menciona, confírmalo con el emisor.")
        if cond:
            revisar.insert(0, "Las condiciones para no pagar anualidad: " + _juntar([f"{corto(o)}, {condicion(o)}" for o in cond], "; ") + ".")
        # the tie that the commercial rule decided on this list, named
        empates = [f"{corto(a)} aparece antes que {corto(b)}" for a, b in zip(cards, cards[1:])
                   if cat(a) is not None and cat(a) == cat(b) and is_client(a) and not is_client(b)]
        empate_txt = (" En esta lista ocurre " + ("una vez" if len(empates) == 1 else f"{len(empates)} veces") + ": " + _juntar(empates, "; ")
                      + ", con el mismo CAT promedio.") if empates else ""
        faq = [{"q": c.get("pregunta_faq") or c["pregunta"],
                "a": f"En el catálogo de FinTienda, con fichas {revisadas}: {_juntar([nombre(o) for o in cards])}."
                     + (" " + _juntar([f"{corto(o)} la exenta {condicion(o)}" for o in cond], "; ") + "." if cond else "")
                     + " La lista incluye solo las tarjetas que revisamos; en el mercado hay otras."}]
        bajos = [o for o in con_cat if cat(o) == cat(con_cat[0])] if con_cat else []
        if bajos and n >= SEL_MIN:
            faq.append({"q": "¿Cuál de estas tarjetas tiene el CAT más bajo?",
                        "a": f"En esta lista, el CAT promedio más bajo es de {cat_txt(bajos[0])}{iva} y corresponde a {_juntar([nombre(o) + (" (" + plain(lst(o)["nota"]) + ")" if lst(o).get("nota") else "") for o in bajos])}, según "
                             + ("sus emisores" if len(bajos) > 1 else "su emisor") + ". El CAT promedio es informativo y no siempre se calcula sobre la misma base: el tuyo depende de tu perfil."})
        if c.get("faq_costos"):
            faq.append({"q": "¿Sin anualidad significa que la tarjeta no tiene costos?",
                        "a": "No. Si no pagas el total de tu estado de cuenta, pagas intereses. "
                             + ("Además, algunas publican una comisión por apertura: " + _juntar(apertura, "; ") + ". " if apertura else "")
                             + "También puede haber cargos por pago tardío o por disponer de efectivo: cuando el emisor los publica, están en la ficha de cada tarjeta."})
        faq.append({"q": "¿FinTienda aprueba o emite estas tarjetas?",
                    "a": "No. FinTienda compara lo que publica cada emisor. La solicitud, la evaluación y la contratación se hacen con el emisor de cada tarjeta."})
        rel = [x for x in (c.get("relacionados") or []) if x.get("href") and (PUB / str(x["href"]).strip("/") / "index.html").is_file()]
        rel_html = "".join(f'<li><a href="{e(x["href"])}">{e(x["txt"])}</a></li>' for x in rel)
        fuentes = "".join(
            f'<li><a href="{e(o["sitio"])}" rel="nofollow noopener">{e(o.get("sitio_txt") or o["sitio"])}</a>: {e(nombre(o))}. '
            f'Revisada el <time datetime="{revisado(o)}">{fecha(revisado(o))}</time>; el detalle de sus fuentes está en <a href="{href_of(o)}">su ficha</a>.</li>'
            for o in cards if o.get("sitio"))
        finder = (PUB / FINDER.strip("/") / "index.html").is_file()
        main = f"""<main>
  <section class="page-hero">
    <div class="wrap">
      <nav class="crumbs" aria-label="Ruta"><a href="/">Inicio</a><span aria-hidden="true">/</span>{crumb_mid("tarjeta")}<span aria-current="page">{e(c['h1'])}</span></nav>
      <h1>{e(c['h1'])}</h1>
      <p class="lead">{e(lead)}</p>
      {f'<p class="sel-p">{e(lead2)}</p>' if lead2 else ''}
    </div>
  </section>
  <hr class="divider">
  <section class="sec">
    <div class="wrap">
      <h2>{e(c['pregunta'])}</h2>
      <p class="sel-p">Datos de cada emisor, con fichas {revisadas}; cada ficha indica su fecha. «—» significa que la ficha no registra ese dato.</p>
      <div class="tablewrap"><table class="vs sel"><thead><tr><th scope="col">Tarjeta</th><th scope="col">Anualidad</th><th scope="col">CAT promedio</th></tr></thead><tbody>{rows}</tbody></table></div>
      {f'<p class="sel-p sel-ad">{e(publi)} <a class="met" href="/como-funciona/">Cómo funciona FinTienda</a>.</p>' if publi else ''}
      {f'<ul class="sel-legal">{legales}</ul>' if legales else ''}
      {f'<p class="sel-next"><a class="more" href="{FINDER}">¿No sabes cuál elegir? Responde 3 preguntas</a></p>' if finder else ''}
    </div>
  </section>
  <section class="sec white">
    <div class="wrap">
      <h2>¿Cómo ordenamos esta lista?</h2>
      <p class="sel-p">{e(c['criterio'])} Las ordenamos por CAT promedio, de menor a mayor. Con el mismo CAT, mostramos primero los productos de empresas con las que trabajamos: <a href="/como-funciona/">cómo funciona FinTienda</a>.{e(empate_txt)}</p>
      <p class="sel-p">Esta lista no es una recomendación ni un ranking de «las mejores»: ordena un dato que publica cada emisor. El CAT promedio lo calcula cada emisor, en fechas distintas y no siempre sobre la misma base (promedio o promedio ponderado, tasa fija o variable). Es informativo y sirve de referencia; no es una cotización. Los datos de cada tarjeta, con su fuente y su fecha, están en su ficha. <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p>
      <h2 class="sel-h">{e(c.get('revisar_titulo') or '¿Qué revisar antes de solicitar?')}</h2>
      <ul class="sel-list">{"".join(f"<li>{e(x)}</li>" for x in revisar)}</ul>
    </div>
  </section>
  <section class="sec" id="preguntas">
    <div class="wrap">
      <h2>Preguntas frecuentes</h2>
      <div class="faq">{faq_html(faq)}</div>
      {f'<h2 class="sel-h">Para saber más</h2><ul class="sel-list">{rel_html}</ul>' if rel_html else ''}
    </div>
  </section>
  <section class="sec white">
    <div class="wrap">
      <h2>Fuentes</h2>
      <p class="sel-p">Sitios oficiales de cada emisor. Así revisamos cada ficha: <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p>
      <ul class="sel-list sel-src">{fuentes}</ul>
    </div>
  </section>
  <style>{SEL_CSS}</style>
</main>"""
        ld = [ORG, WEBSITE,
              {"@type": "CollectionPage", "@id": url, "url": url, "name": c["h1"], "description": c["descripcion"], "inLanguage": "es-MX",
               "isPartOf": {"@id": f"{SITE}/#website"}, "dateModified": last,
               "mainEntity": {"@type": "ItemList", "name": c["h1"], "numberOfItems": n, "itemListOrder": "https://schema.org/ItemListOrderAscending",
                              "itemListElement": [{"@type": "ListItem", "position": i, "name": nombre(o), "url": SITE + href_of(o)} for i, o in enumerate(cards, 1)]}},
              crumbs_ld([("Inicio", "/")] + crumb_mid_ld("tarjeta") + [(c["h1"], path)]), faq_ld(url, faq)]
        page(path, c["titulo"], c["descripcion"], main,
             "index, follow, max-image-preview:large, max-snippet:-1" if indexable else "noindex, follow", ld, nav="tarjetas", own_faq=True)
        SELECCIONES.append({"url": path, "h1": c["h1"], "desc": c["descripcion"], "lastmod": last, "index": indexable, "n": n, "tag": tag,
                            "slugs": [o["slug"] for o in cards]})
    for d in (PUB / "tarjetas").glob("*/index.html"):
        if d.parent.name not in keep and d.parent.name != finder_slug:
            old = d.read_text(encoding="utf-8")
            if GEN in old and 'class="vs sel"' in old:
                shutil.rmtree(d.parent)
    for d in (PUB / "prestamos").glob("*/index.html"):
        if d.parent.name not in keep_prestamos:
            old = d.read_text(encoding="utf-8")
            if GEN in old and 'class="vs sel"' in old:
                shutil.rmtree(d.parent)


SEL_CSS = (".sel td small{display:block;font-weight:400;font-size:13px;color:var(--gris)}.sel tbody tr:not(.sel-sub) th,.sel tbody tr:not(.sel-sub) td{border-bottom:0;padding-bottom:4px}"
           ".sel .sel-sub td{font-weight:400;font-size:14.5px;padding-top:0;color:var(--gris)}.sel .sel-sub b{font-weight:600;color:var(--tinta,inherit)}"
           ".sel-n{display:flex;gap:10px;align-items:center}.sel-n .brand-logo,.sel-n .mono{width:32px;height:32px;flex:none;font-size:15px}"
           "@media(max-width:640px){.sel-n{flex-direction:column;align-items:flex-start;gap:6px}}"
           ".sel-p{margin-top:8px}.sel-ad{font-size:14px;color:var(--gris)}.sel-p+.sel-p{margin-top:10px}.sel-h{margin-top:30px}"
           ".sel-legal{list-style:none;margin-top:14px;font-size:12.5px;line-height:1.45;color:var(--gris)}.sel-legal li+li{margin-top:3px}"
           ".sel-next{margin-top:18px}.sel-list{margin:10px 0 22px 20px;display:grid;gap:8px}.sel-src{font-size:14.5px}")


def selection_links() -> str:
    """One line with the indexable lists, for the hub and the finder page."""
    live = [x for x in SELECCIONES if x["index"]]
    if not live:
        return ""
    return '<p class="hub-note">Listas del catálogo: ' + " · ".join(f'<a href="{x["url"]}">{e(x.get("nombre") or x["h1"])}</a>' for x in live) + ".</p>"


# ─── product hubs /tarjetas/, /prestamos/, /cuentas/ and their sub-hubs ──────────────────────
# The parent page of every product type. Texts: content/hubs.json (outside the admin). Every figure and every fact comes
# from the published cards; a sub-hub names its cards (`marcas`) and a card enters only if its own data say so.
HUBS: dict = {}            # tipo → {"url", "label", "sid", "todas"}: the hubs that will be built on this run (plan_hubs)
HUB_PAGES: list[dict] = []  # built on this run: {"url", "nombre", "desc", "lastmod", "index", "n", "section"}
HUB_OFF: list[str] = []     # sub-hubs switched off in content/hubs.json
HUB_MARK = "<!--ft:hub-->"
HUB_TODAS = {"tarjeta": "Todas las tarjetas de crédito del catálogo, con su CAT y su anualidad",
             "prestamo": "Todos los préstamos del catálogo, con su monto, plazo y CAT",
             "cuenta": "Todas las cuentas del catálogo"}
HUB_SECTION = {"tarjeta": "Tarjetas", "prestamo": "Préstamos", "cuenta": "Cuentas"}
HUB_NEED = ("h1", "titulo", "descripcion", "lead", "pregunta", "criterio")
HUB_SUB_MAX = 0.7           # a sub-hub with more than this share of its parent's products repeats it: noindex, out of sitemap and llms.txt
K_APERTURA = ("comisión de apertura", "comisión por apertura")
K_ATRASO = ("tasa moratoria", "moratoria", "atraso en el pago")
HUB_FOOT_MARK = ("<!--ft:hubs-->", "<!--/ft:hubs-->")


def _nums(text: str) -> list[tuple[float, str]]:
    """Numbers of a fact as (value, as written): «1,234.5%» is one number, not two."""
    return [(float(v.replace(",", "")), v) for v in re.findall(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", text)]
HUB_CSS = (".hub-t.solo tbody tr th,.hub-t.solo tbody tr td{border-bottom:1px solid var(--linea-2);padding-bottom:9px}"
           ".hub-t td small+small{margin-top:3px}.hub-links{margin:10px 0 0 20px;display:grid;gap:8px}")


def hubs_cfg() -> dict:
    f = CONTENT / "hubs.json"
    try:
        cfg = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    except ValueError as ex:
        warn(f"content/hubs.json: не читается ({ex}) — хабы не собраны")
        cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def plan_hubs(entries: list[dict]) -> None:
    """Which hubs this run will build — known before the company pages, whose breadcrumbs point to them."""
    HUBS.clear()
    for c in hubs_cfg().get("hubs") or []:
        tipo = c.get("tipo")
        if tipo not in NAV or not c.get("publicar"):
            continue
        if c.get("slug") != NAV[tipo] or not all(c.get(k) for k in HUB_NEED):
            warn(f"хаб «{c.get('slug')}»: адрес должен быть /{NAV[tipo]}/ и нужны все тексты — не собран")
            continue
        n_tipo = sum(1 for o in entries if o["publicar"] and o["tipo"] == tipo)
        if n_tipo:
            HUBS[tipo] = {"url": f"/{NAV[tipo]}/", "label": str(c.get("crumb") or HUB_SECTION[tipo]), "sid": NAV[tipo], "todas": HUB_TODAS[tipo],
                          "index": n_tipo >= SEL_MIN}


def hub_crumb(tipo: str) -> tuple[str, str]:
    """The middle breadcrumb of a product's page: its hub, or the companies' list while the hub doesn't exist."""
    h = HUBS.get(tipo)
    return (h["label"], h["url"]) if h and h.get("index", True) else ("Empresas", "/emisores/")


def crumb_mid(tipo: str) -> str:
    h = HUBS.get(tipo)
    return f'<a href="{h["url"]}">{e(h["label"])}</a><span aria-hidden="true">/</span>' if h and h.get("index", True) else ""


def crumb_mid_ld(tipo: str) -> list[tuple[str, str]]:
    h = HUBS.get(tipo)
    return [(h["label"], h["url"])] if h and h.get("index", True) else []


def hub_links() -> str:
    """One line with the product hubs, for /emisores/."""
    live = [HUBS[t] for t in ("tarjeta", "prestamo", "cuenta") if t in HUBS]
    if not live:
        return ""
    return '<p class="hub-note">Por producto: ' + " · ".join(f'<a href="{h["url"]}">{e(h["label"])}</a>' for h in live) + ".</p>"


def hub_foot() -> None:
    """The product hubs in the footer of every page (the header hides them on narrow screens). Safe to run on every build."""
    a, b = HUB_FOOT_MARK
    live = [HUBS[t] for t in ("tarjeta", "prestamo", "cuenta") if t in HUBS and (PUB / HUBS[t]["sid"] / "index.html").is_file()]
    block = a + "".join(f'<a href="{h["url"]}">{e(h["label"])}</a>' for h in live) + b if live else ""
    anchor = '<nav class="links" aria-label="Sobre FinTienda">'
    for f in PUB.rglob("*.html"):
        if "admin" in f.parts:
            continue
        s0 = f.read_text(encoding="utf-8")
        s1 = re.sub(re.escape(a) + ".*?" + re.escape(b), "", s0, flags=re.S)
        if block and anchor in s1:
            s1 = s1.replace(anchor, anchor + block, 1)
        if s1 != s0:
            f.write_text(s1, encoding="utf-8")


def hub_nav() -> None:
    """The header menu of every page except the home page: «Tarjetas de crédito», «Préstamos», «Cuentas» lead to the
    hub when it exists, otherwise to the section of the home page. Safe to run on every build."""
    want = {sid: next((h["url"] for h in HUBS.values() if h["sid"] == sid), f"/#{sid}") for sid in HUB_SIDS}

    def fix(m):
        nav = m.group(0)
        for sid, url in want.items():
            nav = nav.replace(f'href="/#{sid}"', f'href="{url}"').replace(f'href="/{sid}/"', f'href="{url}"')
        return nav
    home_f = PUB / "index.html"
    for f in PUB.rglob("*.html"):
        if "admin" in f.parts or f == home_f:
            continue
        s0 = f.read_text(encoding="utf-8")
        s1 = NAV_RE.sub(fix, s0, count=1)
        if s1 != s0:
            f.write_text(s1, encoding="utf-8")


def _hcelda(d: dict | None, label: bool = False) -> str:
    if not d:
        return "—"
    small = plain(d.get("small"))
    pre = f"{e(plain(d.get('dt')))}: " if label else ""
    return pre + e(plain(d.get("dd"))) + (f"<small>{e(small)}</small>" if small else "")


def _hcosto(o: dict) -> str:
    """The CAT fact of a loan's card; if the card publishes no CAT, also its own cost fact under its own label (as in loan_selection)."""
    d = _dato(o, "cat")
    otros = [x for x in list(o.get("costos") or []) + list(o.get("datos") or []) if re.match(r"costo\b", plain(x.get("dt")).lower())]
    if not d:
        return _hcelda(otros[0], label=True) if otros else "—"
    if re.match(r"no lo publica", plain(d.get("dd")).lower()):
        x = otros[0] if otros else None
        mensual = " (mensual; no es un CAT ni es comparable con él)" if x and "mensual" in plain(x.get("dt")).lower() else ""
        extra = (f"<small>{e(plain(x.get('dt')))}: {e(plain(x.get('dd')))}" + (f" {e(plain(x.get('small')))}" if plain(x.get("small")) else "") + f"{mensual}</small>") if x else ""
        return "No publica CAT" + (extra or (f"<small>{e(plain(d.get('small')))}</small>" if plain(d.get("small")) else ""))
    return _hcelda(d)


def _hub_page(c: dict, tipo: str, items: list[dict], path: str, parent: dict | None, subs: list[dict], index_ok: bool = True) -> dict:
    url = SITE + path
    n = len(items)
    indexable = n >= SEL_MIN and index_ok
    nombre = lambda o: plain(o.get("producto") or o["marca"])  # noqa: E731
    corto = lambda o: re.sub(r"^Tarjeta (?:de [Cc]rédito )?", "", nombre(o)) if tipo == "tarjeta" else plain(o["marca"])  # noqa: E731
    emp = lambda o: o.get("empresa") or {}  # noqa: E731
    cat = lambda o: num((o.get("schema") or {}).get("cat_min"))  # noqa: E731
    d_cat = lambda o: _dato(o, "cat") or {}  # noqa: E731
    d_anu = lambda o: _dato(o, *K_ANUALIDAD)  # noqa: E731  — a label that names a version («Anualidad INVEX 0») is shown with the figure
    if tipo == "tarjeta":   # the same order as the lists of cards
        items = sorted(items, key=lambda o: (cat(o) is None, cat(o) or 0, 0 if is_client(o) else 1, num(o.get("orden")) or 0))
    else:
        items = sorted(items, key=lambda o: plain(o["marca"]).lower())
    fechas = sorted(revisado(o) for o in items)
    first, last = fechas[0], fechas[-1]
    desde = str(int(first[8:10])) if first[:7] == last[:7] else fecha(first)
    revisadas = f"revisadas el {fecha(last)}" if first == last else f"revisadas entre el {desde} y el {fecha(last)}"
    lista = _juntar([corto(o) for o in items])
    txt = lambda t: str(t or "").replace("{n}", str(n)).replace("{lista}", lista)  # noqa: E731
    legal = lambda o: (o.get("leyenda_corta") if re.search(r"20\d\d", str(o.get("leyenda_corta") or "")) else "") \
        or o.get("leyenda") or o.get("leyenda_corta") or ""  # noqa: E731
    sel_tag = {x["tag"]: x["url"] for x in SELECCIONES if x.get("tag") and x["index"]}
    lead2 = ""
    if tipo == "tarjeta":
        con_cat = [o for o in items if cat(o) is not None and d_cat(o)]

        def versiones(o: dict) -> list[dict]:
            """Other facts of the card that state a CAT of another version («Versión garantizada: CAT 240.0%»)."""
            return [d for d in (o.get("datos") or []) if d is not d_cat(o) and re.match(r"cat\b", plain(d.get("dd")).lower())
                    and not re.match(r"cat\b", plain(d.get("dt")).lower())]
        nums = [x for o in con_cat for d in [d_cat(o)] + versiones(o) for x in _nums(plain(d.get("dd")))]
        if len(con_cat) >= 2 and nums:
            sin_iva = all("sin iva" in (plain(d_cat(o).get("small")) + " " + plain(legal(o))).lower() for o in con_cat)
            lead2 = (f"El CAT promedio que publican va de {min(nums)[1]}% a {max(nums)[1]}%{' sin IVA' if sin_iva else ''}, contando las versiones de cada tarjeta.")
        for o in items:
            if cat(o) is not None and not legal(o):
                warn(f"хаб {path}: у {o['slug']} показан CAT, но нет leyenda")
            shown = [x[0] for d in [d_cat(o)] + versiones(o) for x in _nums(plain(d.get("dd")))] if d_cat(o) else []
            if cat(o) is None or not shown:
                warn(f"хаб {path}: у {o['slug']} нет CAT в карточке (факт или schema.cat_min) — в списке стоит в конце или с «—»")
            elif abs(min(shown) - cat(o)) > 0.001:
                warn(f"хаб {path}: у {o['slug']} порядок считается по schema.cat_min={cat(o)}, а в таблице показано {min(shown)} — сверить карточку")

        def considerar(o: dict) -> str:   # the same rule as in the lists of cards
            for x in o.get("considerar") or []:
                if not plain(x).lower().startswith("cat promedio"):
                    return fmt(x)
            return "—"

        def cat_celda(o: dict) -> str:
            if not d_cat(o):
                return "—"
            extra = "".join(f"<small>{e(plain(d.get('dt')))}: {e(plain(d.get('dd')))}" + (f", {e(plain(d.get('small')))}" if plain(d.get("small")) else "") + "</small>"
                            for d in versiones(o))
            return _hcelda(d_cat(o)) + extra

        def anu_celda(o: dict) -> str:
            a = d_anu(o)
            base = _hcelda(a, label=bool(a) and plain(a.get("dt")).lower() not in K_ANUALIDAD)
            ap = _dato(o, *K_APERTURA)
            return base + (f"<small>{e(plain(ap.get('dt')))}: {e(plain(ap.get('dd')))}" + (f", {e(plain(ap.get('small')))}" if plain(ap.get("small")) else "") + "</small>" if ap else "")

        def fila(o: dict) -> str:
            tags = [t for t in (o.get("para_quien") or []) if t in TAGS]
            marcas_ = " · ".join(f'<a href="{sel_tag[t]}">{e(TAGS[t])}</a>' if t in sel_tag else e(TAGS[t]) for t in tags)
            return (f'<tr><th scope="row"><span class="sel-n">{mark(o)}<a href="{href_of(o)}" data-offer="{e(o["slug"])}" data-cta="hub">{e(nombre(o))}</a></span></th>'
                    f'<td>{anu_celda(o)}</td><td>{cat_celda(o)}</td></tr>'
                    f'<tr class="sel-sub"><td colspan="3"><b>A considerar:</b> {considerar(o)}<br><b>Características, según su ficha:</b> {marcas_ or "—"}</td></tr>')
        head = '<th scope="col">Tarjeta</th><th scope="col">Anualidad y apertura</th><th scope="col">CAT promedio</th>'
        intro = (f"Datos de cada emisor, con fichas {revisadas}; cada ficha indica su fecha. Si el emisor publica una comisión por apertura, está junto a la anualidad. "
                 "«—» significa que la ficha no registra ese dato.")
        solo = False
    elif tipo == "prestamo":
        sin_cat = [o for o in items if re.match(r"no lo publica", plain(d_cat(o).get("dd")).lower())]
        if sin_cat:
            lead2 = (f"En {len(sin_cat)} de ellos la empresa no publica el CAT: lo indicamos en la tabla." if len(sin_cat) > 1
                     else f"{plain(sin_cat[0]['marca'])} no publica su CAT: lo indicamos en la tabla.")
        def atraso(o: dict) -> str:   # the card's own fact about paying late, the same for every loan; «—» if the card has none
            d = _dato(o, *K_ATRASO)
            if not d:
                return "—"
            return f"{e(plain(d.get('dt')))}: {e(plain(d.get('dd')))}" + (f", {e(plain(d.get('small')))}" if plain(d.get("small")) else "")

        def supervision(o: dict) -> str:
            x = next((x for x in o.get("considerar") or [] if re.search(r"supervisad", plain(x).lower())), None)
            return f"<br><b>Supervisión:</b> {fmt(x)}" if x else ""

        def fila(o: dict) -> str:
            sub = (f"<b>Si te atrasas:</b> {atraso(o)}{supervision(o)}<br><b>Requisitos:</b> "
                   + ("; ".join(e(plain(x)) for x in (o.get("requisitos") or [])) or "—"))
            return (f'<tr><th scope="row"><span class="sel-n">{mark(o)}<span><a href="{href_of(o)}" data-offer="{e(o["slug"])}" data-cta="hub">{e(plain(o["marca"]))}</a>'
                    f'<small>{e(plain(emp(o).get("razon_social")))}</small></span></span></th>'
                    f'<td>{_hcelda(_dato(o, "monto"))}</td><td>{_hcelda(_dato(o, "plazo"))}</td><td>{_hcosto(o)}</td></tr>'
                    f'<tr class="sel-sub"><td colspan="4">{sub}</td></tr>')
        # the heading of the cost column comes from the cards: «CAT promedio (sin IVA)» only if every published CAT is labelled so
        con = [d_cat(o) for o in items if d_cat(o) and not re.match(r"no lo publica", plain(d_cat(o).get("dd")).lower())]
        prom = bool(con) and all(plain(d.get("dt")).lower().startswith("cat promedio") for d in con)
        siva = bool(con) and all("sin iva" in plain(d.get("small")).lower() for d in con)
        cat_head = "CAT promedio (sin IVA)" if prom and siva else ("CAT promedio" if prom else "CAT")
        head = f'<th scope="col">Marca y empresa</th><th scope="col">Monto</th><th scope="col">Plazo</th><th scope="col">{cat_head}</th>'
        intro = (f"Datos de cada empresa, con fichas {revisadas}; cada ficha indica su fecha. Monto, plazo y CAT son los que publica cada empresa; "
                 "bajo cada una está lo que su ficha registra sobre el atraso en el pago y sus requisitos. «—» significa que la ficha no registra ese dato.")
        solo = False
    else:
        def fila(o: dict) -> str:
            datos = "".join(f"<small>{e(plain(d.get('dt')))}: {e(plain(d.get('dd')))}" + (f" ({e(plain(d.get('small')))})" if plain(d.get("small")) else "") + "</small>"
                            for d in (o.get("datos") or []))   # every top fact of the card, not the first three: the cards differ in what they record
            return (f'<tr><th scope="row"><span class="sel-n">{mark(o)}<span><a href="{href_of(o)}" data-offer="{e(o["slug"])}" data-cta="hub">{e(nombre(o))}</a>'
                    f'<small>{e(plain(emp(o).get("razon_social")))}</small></span></span></th><td>{datos or "—"}</td></tr>')
        head = '<th scope="col">Cuenta y empresa</th><th scope="col">Datos principales</th>'
        intro = f"Datos de cada empresa, con fichas {revisadas}; cada ficha indica su fecha."
        solo = True
    rows = "".join(fila(o) for o in items)
    legales = "".join(f"<li>{e(corto(o))}: {fmt(legal(o))}</li>" for o in items if legal(o))
    # the commission line: by the site's setting for the companies we work with
    socios = [plain(o["marca"]) for o in items if is_client(o) or (tipo != "tarjeta" and o.get("tracking_url"))]
    publi = ""
    if socios and SETTINGS.get("aviso_comision_clientes", True):
        publi = (_publi(socios)
                 + (" En la ficha de una tarjeta de una empresa con la que no trabajamos podemos mostrarte un producto de otra empresa, identificado con su nombre."
                    if tipo == "tarjeta" else ""))
    if tipo == "tarjeta":
        empates = [f"{corto(a)} aparece antes que {corto(b)}" for a, b in zip(items, items[1:])
                   if cat(a) is not None and cat(a) == cat(b) and is_client(a) and not is_client(b)]
        empate_txt = (" En esta lista ocurre " + ("una vez" if len(empates) == 1 else f"{len(empates)} veces") + ": " + _juntar(empates, "; ")
                      + ", con el mismo CAT promedio.") if empates else ""
        orden = (f'{e(txt(c["criterio"]))} Las ordenamos por CAT promedio, de menor a mayor. Cuando un emisor publica un CAT distinto por versión, '
                 f'ordenamos por el más bajo y mostramos el rango. Con el mismo CAT, mostramos primero los productos de empresas '
                 f'con las que trabajamos: <a href="/como-funciona/">cómo funciona FinTienda</a>.{e(empate_txt)}')
        aviso = ("Esta lista no es una recomendación ni un ranking: ordena un dato que publica cada emisor. El CAT promedio lo calcula cada emisor, en fechas "
                 "distintas y no siempre sobre la misma base (promedio o promedio ponderado, tasa fija o variable). Es informativo y sirve de referencia; "
                 "no es una cotización. Los datos de cada tarjeta, con su fuente y su fecha, están en su ficha.")
        unidad, otras, ultima = "las tarjetas", "otras", {
            "q": "¿FinTienda aprueba o emite estas tarjetas?",
            "a": "No. FinTienda compara lo que publica cada emisor. La solicitud, la evaluación y la contratación se hacen con el emisor de cada tarjeta."}
    else:
        orden = f'{e(txt(c["criterio"]))} {"Los ordenamos" if tipo == "prestamo" else "Las ordenamos"} por nombre comercial, de la A a la Z.'
        aviso = ("Esta lista no es una recomendación ni un ranking, y FinTienda no califica a las empresas: muestra los datos que publica cada una. "
                 "Los datos de cada producto, con su fuente y su fecha, están en su ficha.")
        if tipo == "prestamo":
            unidad, otras, ultima = "los préstamos", "otros", {
                "q": "¿FinTienda otorga o aprueba estos préstamos?",
                "a": "No. FinTienda compara lo que publica cada empresa y lo que muestran los registros públicos. La solicitud, la evaluación y el contrato se hacen con la empresa que otorga cada préstamo."}
        else:
            unidad, otras, ultima = "las cuentas", "otras", {
                "q": "¿FinTienda abre o administra estas cuentas?",
                "a": "No. FinTienda compara lo que publica cada empresa. La apertura y el contrato se hacen con la empresa que ofrece cada cuenta."}
    faq = [{"q": c.get("pregunta_faq") or c["pregunta"],
            "a": f"En el catálogo de FinTienda, con fichas {revisadas}: {_juntar([nombre(o) for o in items], '; ')}. "
                 f"La lista incluye solo {unidad} que revisamos; en el mercado hay {otras}."}]
    faq += [{"q": x["q"], "a": x["a"]} for x in (c.get("faq") or []) if x.get("q") and x.get("a")
            and all((PUB / h.strip("/") / "index.html").is_file() for h in re.findall(r"\]\((/[^)#\s]*)", x["a"]))]
    faq.append(ultima)
    # links: sub-hubs, lists, the finder, articles, the companies' list
    titles = {a["url"]: a["title"] for a in ARTICLES if not a["noindex"]}
    links: list[tuple[str, str]] = []
    if parent:
        links.append((parent["url"], parent["todas"]))
    links += [(x["url"], x["nombre_corto"]) for x in subs if x["index"]]
    if not parent:   # the neighbouring hubs, open to search only
        links_otros = [(h["url"], h["todas"]) for t, h in HUBS.items() if t != tipo and h.get("index", True)]
    else:
        links_otros = []
    links += [(x["url"], x.get("nombre") or x["h1"]) for x in SELECCIONES if x["index"] and (x.get("section") or "Tarjetas") == HUB_SECTION[tipo]]
    if tipo == "tarjeta" and (PUB / FINDER.strip("/") / "index.html").is_file():
        links.append((FINDER, FINDER_TXT))
    for x in c.get("relacionados") or []:
        h = str(x.get("href") or "")
        if h and (PUB / h.strip("/") / "index.html").is_file():
            links.append((h, titles.get(h) or str(x.get("txt") or h)))
    links += links_otros
    links.append(("/emisores/", "Todas las empresas del catálogo de FinTienda"))
    seen: set = set()
    links = [(h, t) for h, t in links if h != path and not (h in seen or seen.add(h))]
    links_html = "".join(f'<li><a href="{e(h)}">{e(t)}</a></li>' for h, t in links)
    revisar = "".join(f"<li>{fmt(x)}</li>" for x in (c.get("revisar") or [])
                      if all((PUB / h.strip("/") / "index.html").is_file() for h in re.findall(r"\]\((/[^)#\s]*)", str(x))))
    fuentes = "".join(
        f'<li><a href="{e(o["sitio"])}" rel="nofollow noopener">{e(o.get("sitio_txt") or o["sitio"])}</a>: {e(nombre(o))}. '
        f'Revisada el <time datetime="{revisado(o)}">{fecha(revisado(o))}</time>; el detalle de sus fuentes está en <a href="{href_of(o)}">su ficha</a>.</li>'
        for o in items if o.get("sitio"))
    crumbs = [("Inicio", "/")] + ([(parent["label"], parent["url"])] if parent else []) + [(str(c.get("crumb") or c["h1"]), path)]
    crumbs_html = "".join(f'<a href="{u}">{e(t)}</a><span aria-hidden="true">/</span>' for t, u in crumbs[:-1]) + f'<span aria-current="page">{e(crumbs[-1][0])}</span>'
    cols = head.count("<th ")
    finder_p = (f'<p class="sel-next"><a class="more" href="{FINDER}">¿No sabes cuál elegir? Responde 3 preguntas</a></p>'
                if tipo == "tarjeta" and (PUB / FINDER.strip("/") / "index.html").is_file() else "")
    remate = " ".join(x for x in (lead2, txt(c.get("remate"))) if x)
    main = f"""<main>{HUB_MARK}
  <section class="page-hero">
    <div class="wrap">
      <nav class="crumbs" aria-label="Ruta">{crumbs_html}</nav>
      <h1>{e(c['h1'])}</h1>
      <p class="lead">{e(txt(c['lead']))}</p>
      {f'<p class="sel-p">{e(remate)}</p>' if remate else ''}
    </div>
  </section>
  <hr class="divider">
  <section class="sec">
    <div class="wrap">
      <h2>{e(c['pregunta'])}</h2>
      <p class="sel-p">{e(intro)}</p>
      <div class="tablewrap"><table class="vs sel hub-t{' solo' if solo else ''}" data-cols="{cols}"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>
      {f'<p class="sel-p sel-ad">{e(publi)} <a class="met" href="/como-funciona/">Cómo funciona FinTienda</a>.</p>' if publi else ''}
      {f'<ul class="sel-legal">{legales}</ul>' if legales else ''}
      {finder_p}
    </div>
  </section>
  <section class="sec white">
    <div class="wrap">
      <h2>¿Cómo ordenamos esta lista?</h2>
      <p class="sel-p">{orden}</p>
      <p class="sel-p">{aviso} <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p>
      {f'<h2 class="sel-h">{e(c.get("revisar_titulo") or "¿Qué revisar antes de solicitar?")}</h2><ul class="sel-list">{revisar}</ul>' if revisar else ''}
      <h2 class="sel-h">Listas y guías relacionadas</h2>
      <ul class="hub-links">{links_html}</ul>
    </div>
  </section>
  <section class="sec" id="preguntas">
    <div class="wrap">
      <h2>Preguntas frecuentes</h2>
      <div class="faq">{faq_html(faq)}</div>
    </div>
  </section>
  <section class="sec white">
    <div class="wrap">
      <h2>Fuentes</h2>
      <p class="sel-p">Sitios oficiales de cada empresa. Así revisamos cada ficha: <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p>
      <ul class="sel-list sel-src">{fuentes}</ul>
    </div>
  </section>
  <style>{SEL_CSS}{SEL_CSS_PRESTAMOS}{HUB_CSS}</style>
</main>"""
    ld = [ORG, WEBSITE,
          {"@type": "CollectionPage", "@id": url, "url": url, "name": c["h1"], "description": c["descripcion"], "inLanguage": "es-MX",
           "isPartOf": {"@id": f"{SITE}/#website"}, "dateModified": last,
           "mainEntity": {"@type": "ItemList", "name": c["h1"], "numberOfItems": n,
                          "itemListOrder": "https://schema.org/ItemListOrderAscending" if tipo == "tarjeta" else "https://schema.org/ItemListUnordered",
                          "itemListElement": [{"@type": "ListItem", "position": i, "name": nombre(o), "url": SITE + href_of(o)} for i, o in enumerate(items, 1)]}},
          crumbs_ld(crumbs), faq_ld(url, faq)]
    page(path, c["titulo"], c["descripcion"], main,
         "index, follow, max-image-preview:large, max-snippet:-1" if indexable else "noindex, follow", ld, nav=NAV[tipo], own_faq=True,
         nav_self=parent is None)
    return {"url": path, "nombre": re.sub(r"\s*·\s*FinTienda$", "", c["titulo"]), "nombre_corto": str(c.get("crumb") or c["h1"]), "desc": c["descripcion"],
            "lastmod": last, "index": indexable, "n": n, "section": HUB_SECTION[tipo], "sub": bool(parent), "slugs": [o["slug"] for o in items]}


def product_hubs(entries: list[dict]) -> None:
    HUB_PAGES.clear()
    HUB_OFF.clear()
    cfg = hubs_cfg()
    built: set = set()
    by_sid = {h["sid"]: (t, h) for t, h in HUBS.items()}
    subs_of: dict = {}
    for c in cfg.get("subhubs") or []:
        slug, padre = str(c.get("slug") or ""), str(c.get("padre") or "")
        if not c.get("publicar"):
            HUB_OFF.append(f"/{padre}/{slug}/")
            continue
        if padre not in by_sid or not SEL_SLUG.fullmatch(slug) or not all(c.get(k) for k in HUB_NEED):
            warn(f"под-хаб «{padre}/{slug}»: нет хаба-родителя, неверный адрес или не хватает текстов — не собран")
            continue
        tipo, parent = by_sid[padre]
        path = f"/{padre}/{slug}/"
        if (PUB / padre / slug / "index.html").is_file() and HUB_MARK not in (PUB / padre / slug / "index.html").read_text(encoding="utf-8"):
            warn(f"под-хаб {path}: адрес занят другой страницей — не собран")
            continue
        marcas = [str(x) for x in (c.get("marcas") or [])]
        empieza = str(c.get("producto_empieza") or "").lower()
        ok = lambda o: bool(o["publicar"] and o.get("indexar") and o["tipo"] == tipo  # noqa: E731
                            and (not empieza or plain(o.get("producto")).lower().startswith(empieza)))
        items = [o for o in entries if o["slug"] in marcas and ok(o)]
        for sl in marcas:
            if sl not in {o["slug"] for o in items}:
                warn(f"под-хаб {path}: карточка «{sl}» не вошла (не опубликована, закрыта от поиска или её данные не подтверждают тип)")
        if empieza:
            for o in entries:
                if ok(o) and o["slug"] not in marcas:
                    warn(f"под-хаб {path}: карточка «{o['slug']}» подходит по правилу, но её нет в списке marcas — страница будет неполной")
        if len(items) < SEL_MIN:   # a thin sub-hub is not built at all: its parent already lists these products
            warn(f"под-хаб {path}: меньше {SEL_MIN} продуктов — не собран")
            continue
        n_padre = sum(1 for o in entries if o["publicar"] and o["tipo"] == tipo)
        repite = n_padre and len(items) / n_padre > HUB_SUB_MAX
        if repite:
            warn(f"под-хаб {path}: {len(items)} из {n_padre} продуктов родителя (больше {int(HUB_SUB_MAX * 100)}%) — закрыт от поиска, вне sitemap и llms.txt")
        made = _hub_page(c, tipo, items, path, parent, [], index_ok=not repite)
        HUB_PAGES.append(made)
        subs_of.setdefault(padre, []).append(made)
        built.add(path)
    mains: list[dict] = []
    for c in cfg.get("hubs") or []:
        tipo = c.get("tipo")
        if tipo not in HUBS or c.get("slug") != HUBS[tipo]["sid"]:
            continue
        items = [o for o in entries if o["publicar"] and o["tipo"] == tipo]
        path = HUBS[tipo]["url"]
        mains.append(_hub_page(c, tipo, items, path, None, subs_of.get(HUBS[tipo]["sid"], [])))
        built.add(path)
    HUB_PAGES[:0] = mains
    for sid in HUB_SIDS:   # the hubs of earlier builds that are no longer built
        for f in [PUB / sid / "index.html"] + list((PUB / sid).glob("*/index.html")):
            rel = "/" + f.parent.relative_to(PUB).as_posix() + "/"
            if f.is_file() and rel not in built and HUB_MARK in f.read_text(encoding="utf-8"):
                f.unlink()
                if not any(f.parent.iterdir()):
                    f.parent.rmdir()


# ─── hub /emisores/ ───────────────────────────────────────────────────────────
def hub(entries: list[dict]) -> None:
    live = [o for o in entries if o["publicar"]]
    groups = []
    for tipo, title in (("tarjeta", "Tarjetas de crédito"), ("prestamo", "Préstamos en línea"), ("cuenta", "Cuentas digitales")):
        items = [o for o in live if o["tipo"] == tipo]
        if not items:
            continue
        lis = "".join(
            f'<li><a class="hub-item" href="{href_of(o)}">{mark(o)}<span><b>{e(o["marca"])}</b><small>'
            f'{" · ".join(plain(x.get("dt", "")) + " " + plain(x.get("dd", "")) for x in o["datos"][:3])}</small></span></a></li>'
            for o in items)
        groups.append(f'<h2 class="hub-h">{title}</h2><ul class="hub-list">{lis}</ul>')
    last = max([revisado(o) for o in live] or [TODAY])
    main = f"""<main>
  <section class="page-hero">
    <div class="wrap">
      <nav class="crumbs" aria-label="Ruta"><a href="/">Inicio</a><span aria-hidden="true">/</span><span aria-current="page">Empresas</span></nav>
      <h1>Empresas en FinTienda</h1>
      <p class="lead">Fichas de las empresas cuyos productos mostramos: costos, requisitos, quién otorga cada producto y su registro, con la fuente y la fecha en que los revisamos.</p>
    </div>
  </section>
  <hr class="divider">
  <section class="sec">
    <div class="wrap">
      {''.join(groups) or '<p>Pronto publicaremos las primeras fichas.</p>'}
      <p class="hub-note">Actualizado el <time datetime="{last}">{fecha(last)}</time>. Si una empresa no publica un dato, por ejemplo el CAT, lo decimos en su ficha. <a class="met" href="/metodologia/">Cómo revisamos los datos</a>.</p>
      {selection_links()}
      {hub_links()}
    </div>
  </section>
</main>"""
    ld = [ORG, WEBSITE, {"@type": "CollectionPage", "@id": f"{SITE}/emisores/", "url": f"{SITE}/emisores/", "name": "Empresas en FinTienda",
                         "inLanguage": "es-MX", "isPartOf": {"@id": f"{SITE}/#website"}, "dateModified": last,
                         "mainEntity": {"@type": "ItemList", "itemListElement": [
                             {"@type": "ListItem", "position": i, "url": SITE + href_of(o), "name": o["marca"]} for i, o in enumerate(live, 1)]}},
          crumbs_ld([("Inicio", "/"), ("Empresas", "/emisores/")])]
    page("/emisores/", "Empresas en FinTienda: tarjetas, préstamos y cuentas · FinTienda",
         "Fichas de las empresas del catálogo de FinTienda: costos, requisitos, quién otorga cada producto y su registro, con fuente y fecha.",
         main, "index, follow, max-image-preview:large, max-snippet:-1" if len(live) >= 3 else "noindex, follow", ld)


def clean_generated(keep: set[str]) -> list[str]:
    """Remove pages this script made earlier that are no longer published (deleted or switched off in the admin)."""
    gone = []
    for f in (PUB / "emisores").glob("*/index.html"):
        slug = f.parent.name
        if slug not in keep and GEN in f.read_text(encoding="utf-8"):
            shutil.rmtree(f.parent)
            gone.append(slug)
    return gone


# ─── published cards for the functions ───────────────────────────────────────
def ofertas_module(entries: list[dict]) -> None:
    """netlify/lib/ofertas.gen.mjs: what /go/<slug>/, /api/lead and the sheet need to know about each card."""
    out = {}
    for o in entries:
        if not o["publicar"]:
            continue
        target = (o.get("tracking_url") or "").strip()
        if target and not re.match(r"https://", target):
            warn(f"{o['slug']}: tracking_url должен начинаться с https:// — используется сайт компании")
            target = ""
        if not target and o["sync"] and not integration(o["slug"]):
            # cards without a Sync offer (Nu, Klar…) simply link to the company: nothing is missing there
            warn(f"{o['slug']}: нет трекинг-ссылки Sync — клики не оплачиваются")
        out[o["slug"]] = {"marca": o["marca"], "tipo": o["tipo"], "url": o["sitio"], "tracking": target, "form": form_mode(o)}
    body = json.dumps(out, ensure_ascii=False, indent=2)
    f = ROOT / "netlify" / "lib" / "ofertas.gen.mjs"
    f.write_text("// GENERATED by seo/build_site.py from content/empresas/*.json on every build. Do not edit:\n"
                 "// change the card in the admin (/admin/) instead.\n"
                 f"export const OFERTAS = {body};\n", encoding="utf-8")


def redirects_cleanup() -> None:
    """/go/<slug>/ is a function now (netlify/functions/go.mjs): drop the rules earlier builds wrote to _redirects."""
    f = PUB / "_redirects"
    if not f.exists():
        return
    txt = f.read_text(encoding="utf-8")
    new = re.sub(r"\n?# ofertas:inicio.*?# ofertas:fin\n?", "\n", txt, flags=re.S).rstrip() + "\n"
    if new != txt:
        f.write_text(new, encoding="utf-8")


# ─── articles (content/articulos/*.md -> /blog/) ─────────────────────────────
_DQ_ESC = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
           "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029"}


def _yaml_fold(first: str, cont: list[str], dq: bool = False) -> str:
    """YAML line folding for plain and quoted values: a line break is a space, an empty line is a newline,
    and in "double quotes" a backslash at the end of a line joins the lines with nothing in between."""
    out, blanks = first.rstrip(), 0
    for ln in (c.strip() for c in cont):
        if not ln:
            blanks += 1
            continue
        tail = len(out) - len(out.rstrip("\\"))
        if dq and tail % 2:
            out = out[:-1] + "\n" * blanks + ln
        else:
            out += ("\n" * blanks if blanks else " ") + ln
        blanks = 0
    return out


def _yaml_scalar(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")
    if len(v) >= 2 and v[0] == v[-1] == '"':
        def esc(m: re.Match) -> str:
            c = m.group(1)
            return chr(int(c[1:], 16)) if c[0] in "xuU" and len(c) > 1 else _DQ_ESC.get(c, c)
        return re.sub(r"\\(x[0-9A-Fa-f]{2}|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|.)", esc, v[1:-1])
    return v


def yaml_frontmatter(text: str) -> tuple[dict, str]:
    """Front matter as the admin (Decap CMS) writes it: plain or quoted values, long ones folded over several
    lines, block values (> >- | |-) and lists of plain values. Nested maps are not used and are skipped."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    lines, meta, i = text[3:end].strip("\n").splitlines(), {}, 0
    while i < len(lines):
        m = re.match(r"^([A-Za-z_][\w-]*):(?:[ \t]+(.*))?$", lines[i])
        i += 1
        if not m:
            continue
        k, v = m.group(1).lower(), (m.group(2) or "").strip()
        cont = []
        while i < len(lines) and (lines[i][:1] in (" ", "\t") or not lines[i].strip()):
            cont.append(lines[i])
            i += 1
        while cont and not cont[-1].strip():
            cont.pop()
        if re.match(r"^[>|][1-9]?[-+]?[1-9]?(\s+#.*)?$", v):
            body = [c for c in cont]
            ind = min((len(c) - len(c.lstrip()) for c in body if c.strip()), default=0)
            body = [c[ind:].rstrip() for c in body]
            if v.startswith("|"):
                v = "\n".join(body)
            else:
                v, blanks = "", 0
                for ln in body:
                    if not ln:
                        blanks += 1
                        continue
                    v += ("\n" * blanks if blanks else (" " if v else "")) + ln
                    blanks = 0
        elif not v and cont:
            items = [c.strip() for c in cont if c.strip()]
            if items and items[0].startswith("-"):
                v = ", ".join(_yaml_scalar(x[1:].strip()) for x in items if x.startswith("-"))
            elif any(re.match(r"^[\w-]+:(\s|$)", x) for x in items):
                v = ""  # nested map: not part of the article format
            else:
                v = _yaml_fold("", cont).strip()
        else:
            v = _yaml_scalar(_yaml_fold(v, cont, dq=v.startswith('"')))
        meta[k] = v
    return meta, text[end + 4:].lstrip("\n")


_md_inline_base = G.md_inline


def md_inline(text: str) -> str:
    """geo_seo's inline Markdown plus what the admin editor writes: backslash escapes (\\[ \\* \\_ …)
    and images ![alt](/uploads/x.webp)."""
    keep: list[str] = []

    def hold(markup: str) -> str:
        keep.append(markup)
        return f"\x00{len(keep) - 1}\x00"
    text = re.sub(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)',
                  lambda m: hold(f'<img src="{html.escape(m.group(2))}" alt="{html.escape(m.group(1))}" loading="lazy">'), text)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", lambda m: hold(html.escape(m.group(1))), text)
    return re.sub(r"\x00(\d+)\x00", lambda m: keep[int(m.group(1))], _md_inline_base(text))


G.md_inline = md_inline


def md_body(body: str) -> str:
    """A backslash at the end of a line (a line break in the editor) would show as «\\»: drop it outside code."""
    parts = re.split(r"(^```.*?^```[^\n]*$)", body, flags=re.S | re.M)
    return "".join(x if x.startswith("```") else re.sub(r"\\\n", "\n", x) for x in parts)


def local_fetch(url: str, timeout: int = 10):
    """geo_seo.py fetches the site to copy its look; at build time the site is the public/ folder."""
    if url.startswith(SITE + "/"):
        path = url[len(SITE):].split("?")[0].split("#")[0]
        f = PUB / path.lstrip("/")
        if f.is_dir() or path.endswith("/"):
            f = f / "index.html"
        if f.is_file():
            return G.Resp(url, 200, {}, f.read_text(encoding="utf-8"))
        return G.Resp(url, 404, error="HTTP 404")
    return G.Resp(url, error="offline build")


def articles() -> list[str]:
    src = CONTENT / "articulos"
    files = sorted(src.glob("*.md")) if src.is_dir() else []
    out_dir = PUB / BLOG.strip("/")
    if out_dir.exists():
        shutil.rmtree(out_dir)
    old = PUB / "guias"  # the section's earlier address
    if old != out_dir and old.exists():
        shutil.rmtree(old)
    if not files:
        return []
    tmp = ROOT / ".build-articulos"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    ART_REPORT.clear()
    ART_TEMA.clear()
    for f in files:
        meta, body = yaml_frontmatter(f.read_text(encoding="utf-8"))
        body = md_body(body)
        if str(meta.get("draft", "")).lower() in ("true", "yes", "1"):
            print(f"  · {f.name}: черновик, не публикуется")
            ART_REPORT[f.name] = {"title": meta.get("title") or f.stem, "estado": "черновик"}
            continue
        meta.setdefault("slug", f.stem)
        for k in ("date", "updated"):
            if meta.get(k):
                meta[k] = str(meta[k])[:10]
        if str(meta.get("image", "")).startswith("/"):  # the admin writes /uploads/x.webp; og:image needs a full URL
            meta["image"] = SITE + meta["image"]
        keep = ["title", "h1", "description", "slug", "author", "author_url", "date", "updated", "keywords", "image", "eyebrow", "tema"]
        tema = str(meta.get("tema") or "").strip().lower()
        if tema and tema not in ART_TEMAS:
            warn(f"статья {f.name}: тема «{tema}» не из списка ({', '.join(ART_TEMAS)}) — блок ссылок на каталог не добавлен")
            meta.pop("tema")
        elif tema:
            meta["tema"] = tema
            ART_TEMA[str(meta["slug"])] = tema
        fm = "\n".join(f"{k}: {str(meta[k]).replace(chr(10), ' ')}" for k in keep if meta.get(k))
        (tmp / f.name).write_text(f"---\n{fm}\n---\n\n{body}", encoding="utf-8")
    md = sorted(tmp.glob("*.md"))
    if not md:
        shutil.rmtree(tmp)
        return []
    G.fetch = local_fetch
    cfg = json.loads(json.dumps(CFG))
    cfg["article_ext"] = "/"
    style = G.get_style(cfg, verbose=False)
    md.sort(key=lambda f: (G.parse_frontmatter(f.read_text("utf-8"))[0].get("date", ""), f.name))
    built, done = [], []
    for f in md:
        why = ""
        try:
            x = G.build_one(cfg, f, style, out_dir, preview=False, force=False, verbose=False, against=list(done))
        except SystemExit as ex:
            why = str(ex)
            warn(f"статья {f.name}: {ex}")
            x = None
        except Exception as ex:  # noqa: BLE001
            why = f"{type(ex).__name__}: {ex}"
            warn(f"статья {f.name}: {why}")
            x = None
        meta, body = G.parse_frontmatter(f.read_text("utf-8"))
        fixes = [f"{c.title}: {c.fix}" for c in sorted(G.lint_article(meta, body, SITE), key=lambda c: c.points - c.max)
                 if c.status != "pass" and c.fix][:6]
        if x:
            built.append(x)
            done.append(f)
            ART_REPORT[f.name] = {"title": x["title"], "url": x["url"], "score": x["score"], "fixes": fixes,
                                  "estado": "noindex" if x["noindex"] else "в индексе"}
        else:
            warn(f"статья {f.name} не собрана: см. сообщение выше (заглушки [FUENTE], дубль заголовка)")
            ART_REPORT[f.name] = {"title": meta.get("title") or f.stem, "estado": "не собрана", "fixes": fixes,
                                  "motivo": why or "заглушки [FUENTE] или такой же заголовок, как у другой статьи"}
    for f in out_dir.glob("*.html"):  # /blog/slug/ like the rest of the site
        if f.name != "index.html":
            d = out_dir / f.stem
            d.mkdir(exist_ok=True)
            f.replace(d / "index.html")
    live = sorted([b for b in built if not b["noindex"]], key=lambda b: b["date"], reverse=True)
    (out_dir / "index.html").write_text(G.build_hub(cfg, style, live), encoding="utf-8")
    for f in out_dir.rglob("index.html"):  # root-relative links and assets, absolute only in canonical/og/JSON-LD
        s = f.read_text(encoding="utf-8")
        head, sep, body = s.partition("</head>")
        head = re.sub(r'(<link rel="(?:stylesheet|icon|apple-touch-icon|preload)"[^>]*href=")' + re.escape(SITE) + "/", r"\1/", head)
        body = re.sub(r'((?:href|src)=")' + re.escape(SITE) + "/", r"\1/", body)
        rv = reviewer_html()
        if rv and 'class="geo-meta"' in body and "Revisado por" not in body:
            body = re.sub(r'(<p class="geo-meta">.*?</time>)', lambda m: m.group(1) + " · " + rv, body, count=1, flags=re.S)
        f.write_text(head + sep + body, encoding="utf-8")
    shutil.rmtree(tmp)
    for b in built:
        state = f"noindex (оценка {b['score']} < {cfg.get('article_min_score', 70)})" if b["noindex"] else f"оценка {b['score']}"
        print(f"  ✓ статья {b['url']} — {state}")
    ARTICLES[:] = built
    return [b["url"] for b in live]


ARTICLES: list[dict] = []
ART_REPORT: dict[str, dict] = {}
ART_TEMAS = {"prestamos": "prestamo", "tarjetas": "tarjeta"}   # frontmatter `tema` → the type of the catalog's cards
ART_TEMA: dict[str, str] = {}   # slug → tema, for the articles of this run


# ─── internal links: «También en FinTienda» on the company pages, «En el catálogo de FinTienda» in the articles ──────
# Both blocks are written after the lists, the hubs and the articles are built, so they link only to pages that exist
# on this run and are open to search. Nothing in them is an opinion: the neighbours of a card are chosen by its data.
REL_MAX = 8      # links in the block of a company page
REL_VECINOS = 5  # of them, other cards of the same type
REL_CSS = ("<style>.rel-l{list-style:disc;padding-left:20px;display:grid;gap:2px;margin-top:8px;font-size:15.5px}"
           ".rel-l a{display:inline-block;padding:6px 0}.rel h3{font-size:16px;margin-top:18px}.rel .src{margin-top:8px}</style>")
REL_TODAS = {"tarjeta": "Todas las tarjetas de crédito", "prestamo": "Todos los préstamos en línea", "cuenta": "Todas las cuentas digitales"}
REL_OTRAS = {"tarjeta": ("Otras tarjetas del catálogo", "Ordenadas", "las"), "prestamo": ("Otros préstamos del catálogo", "Ordenados", "los"),
             "cuenta": ("Otras cuentas del catálogo", "Ordenadas", "las")}
FINDER_TXT = "¿Qué tarjeta de crédito me conviene? Responde 3 preguntas"


def vecinos(o: dict, entries: list[dict], n: int) -> list[dict]:
    """Other published cards of the same type that are open to search: the closest by `schema.cat_min` first; the cards
    without a CAT after them, by `orden`. A card that has no CAT itself gets its neighbours by `orden`. Ties: `orden`, slug."""
    cat = lambda x: num((x.get("schema") or {}).get("cat_min"))  # noqa: E731
    orden = lambda x: num(x.get("orden")) or 0  # noqa: E731
    pool = [x for x in entries if x is not o and x["publicar"] and x.get("indexar") and x["tipo"] == o["tipo"]]
    mine = cat(o)
    if mine is None:
        pool.sort(key=lambda x: (orden(x), x["slug"]))
    else:
        pool.sort(key=lambda x: (cat(x) is None, abs(cat(x) - mine) if cat(x) is not None else 0, orden(x), x["slug"]))
    return pool[:max(n, 0)]


def listas_de(o: dict) -> list[tuple[str, str]]:
    """The lists and sub-hubs built on this run that include the card and are open to search: (address, name)."""
    out = [(x["url"], x.get("nombre") or x["h1"]) for x in SELECCIONES if x["index"] and o["slug"] in (x.get("slugs") or [])]
    out += [(x["url"], x["nombre_corto"]) for x in HUB_PAGES if x.get("sub") and x["index"] and o["slug"] in (x.get("slugs") or [])]
    return out


def related_block(o: dict, entries: list[dict]) -> str:
    tipo, marca = o["tipo"], plain(o["marca"])
    top: list[tuple[str, str]] = []
    h = HUBS.get(tipo)
    if h and h.get("index", True) and (PUB / h["sid"] / "index.html").is_file():
        top.append((h["url"], REL_TODAS[tipo]))
    top += listas_de(o)
    art = next((a for a in ARTICLES if not a["noindex"] and a["url"] == f"{BLOG}{o['slug']}-es-confiable/"), None)
    if art:
        top.append((art["url"], art["title"]))
    top = top[:REL_MAX - 3]
    cerca = vecinos(o, entries, min(REL_VECINOS, REL_MAX - len(top)))
    con_aviso = SETTINGS.get("aviso_comision_clientes", True)
    # the commission line brings its own link («Cómo funciona FinTienda»): it counts towards the limit
    while con_aviso and any(is_client(x) for x in cerca) and len(top) + len(cerca) + 1 > REL_MAX:
        cerca = cerca[:-1]
    if not top and not cerca:
        return ""
    cat = lambda x: num((x.get("schema") or {}).get("cat_min"))  # noqa: E731
    titulo, ordenadas, art_ = REL_OTRAS[tipo]
    if cat(o) is None or not any(cat(x) is not None for x in cerca):
        regla = "En el orden del catálogo de FinTienda; no es una recomendación."
    elif all(cat(x) is not None for x in cerca):
        regla = f"{ordenadas} por CAT promedio más cercano al de {marca}; no es una recomendación."
    else:
        regla = (f"{ordenadas} por CAT promedio más cercano al de {marca}; al final, {art_} que no tienen CAT promedio en su ficha, "
                 "en el orden del catálogo. No es una recomendación.")
    socios = [plain(x["marca"]) for x in cerca if is_client(x)]
    publi = _publi(socios) if con_aviso else ""
    li_top = "".join(f'<li><a href="{e(u)}">{e(t)}</a></li>' for u, t in top)
    li_cerca = "".join(f'<li><a href="{href_of(x)}" data-offer="{e(x["slug"])}" data-cta="relacionado">{e(plain(x.get("producto") or x["marca"]))}</a></li>'
                       for x in cerca)
    return ('<section class="rel" aria-labelledby="rel-t"><h2 id="rel-t">También en FinTienda</h2>'
            + (f'<ul class="rel-l">{li_top}</ul>' if li_top else "")
            + (f'<h3>{titulo}</h3><ul class="rel-l">{li_cerca}</ul><p class="src">{e(regla)}</p>' if li_cerca else "")
            + (f'<p class="small aviso-com">{e(publi)} <a class="met" href="/como-funciona/">Cómo funciona FinTienda</a>.</p>' if publi else "")
            + REL_CSS + "</section>")


def related_blocks(entries: list[dict]) -> None:
    """Fill the marker of every company page built on this run."""
    for o in entries:
        f = PUB / "emisores" / o["slug"] / "index.html"
        if not o["publicar"] or o["pagina"] or not f.is_file():
            continue
        s0 = f.read_text(encoding="utf-8")
        if REL_MARK not in s0:
            continue
        try:
            block = related_block(o, entries)
        except Exception as ex:  # noqa: BLE001
            warn(f"{o['slug']}: блок «También en FinTienda» не собран ({type(ex).__name__}: {ex})")
            block = ""
        f.write_text(s0.replace(REL_MARK, block, 1), encoding="utf-8")


def _main_links(doc: str) -> set[str]:
    """Internal addresses linked from <main> of a built page, outside <nav>."""
    m = re.search(r"<main\b.*?</main>", doc, re.S)
    body = re.sub(r"<nav\b.*?</nav>", "", m.group(0) if m else "", flags=re.S)
    return {h.split("#")[0] for h in re.findall(r'<a\b[^>]*?href="(/[^"]*)"', body)}


ART_CARDS = 3   # links to cards in one article, counting those its text already has


def article_catalog(entries: list[dict]) -> None:
    """A block at the end of every article with a `tema`: the hub of the theme, its lists and the first cards by `orden`
    among the companies we work with. Only what the article's own text doesn't link yet; nothing to add — no block."""
    for a in ARTICLES:
        slug = a["url"].strip("/").split("/")[-1]
        tema = ART_TEMA.get(slug)
        f = PUB / a["url"].strip("/") / "index.html"
        if not tema or not f.is_file():
            continue
        tipo = ART_TEMAS[tema]
        s0 = f.read_text(encoding="utf-8")
        have = _main_links(s0)
        cand: list[tuple[str, str]] = []
        h = HUBS.get(tipo)
        if h and h.get("index", True) and (PUB / h["sid"] / "index.html").is_file():
            cand.append((h["url"], h["todas"]))
        cand += [(x["url"], x.get("nombre") or x["h1"]) for x in SELECCIONES if x["index"] and (x.get("section") or "Tarjetas") == HUB_SECTION[tipo]]
        if tipo == "tarjeta" and (PUB / FINDER.strip("/") / "index.html").is_file():
            cand.append((FINDER, FINDER_TXT))
        lis = "".join(f'<li><a href="{e(u)}">{e(t)}</a></li>' for u, t in cand if u not in have)
        del_tipo = [o for o in entries if o["publicar"] and o.get("indexar") and o["tipo"] == tipo]
        ya = sum(1 for o in del_tipo if href_of(o) in have)
        socios = sorted((o for o in del_tipo if is_client(o) and href_of(o) not in have), key=lambda o: (num(o.get("orden")) or 0, o["slug"]))
        socios = [] if ya else socios[:ART_CARDS]   # a text that already links cards (a review of one company) gets no more cards, only the hub and lists
        lis += "".join(f'<li><a href="{href_of(o)}" data-offer="{e(o["slug"])}" data-cta="articulo">{e(plain(o.get("producto") or o["marca"]))}: '
                       'ficha con costos y requisitos</a></li>' for o in socios)
        if not lis:
            continue
        publi = _publi([plain(o["marca"]) for o in socios]) if SETTINGS.get("aviso_comision_clientes", True) else ""
        block = ('<!--ft:cat--><section class="sec"><div class="wrap"><h2>En el catálogo de FinTienda</h2>'
                 f'<div class="geo-prose" style="margin-top:14px"><ul>{lis}</ul>'
                 + (f'<p>{e(publi)} <a class="met" href="/como-funciona/">Cómo funciona FinTienda</a>.</p>' if publi else "")
                 + "</div></div></section><!--/ft:cat-->\n")
        i = s0.find("<h2>Artículos relacionados</h2>")
        i = s0.rfind("<section", 0, i) if i >= 0 else s0.find("</article>")
        if i < 0:
            warn(f"статья {slug}: не нашлось места для блока ссылок на каталог")
            continue
        f.write_text(s0[:i] + block + s0[i:], encoding="utf-8")


# ─── sitemap, llms.txt, llms-full.txt ─────────────────────────────────────────
def seo_files(entries: list[dict], po: dict) -> None:
    c = site_cfg(entries, po)
    pages = list(c["pages"])
    live_art = [a for a in ARTICLES if not a["noindex"]]
    if live_art:
        pages.append({"url": BLOG, "title": c.get("blog_title") or "Blog", "section": "Blog", "priority": 0.7,
                      "description": c.get("blog_description") or "Artículos de FinTienda sobre tarjetas, préstamos y cuentas.",
                      "lastmod": max(a["entry"].get("lastmod", TODAY) for a in live_art)})
        pages += [{"url": a["url"], "title": a["title"], "description": a["description"], "section": "Blog",
                   "priority": 0.6, "lastmod": a["entry"].get("lastmod", TODAY)} for a in live_art]
    (PUB / "sitemap.xml").write_text(G.gen_sitemap(c, pages), encoding="utf-8")
    (PUB / "llms.txt").write_text(G.gen_llms(c, pages), encoding="utf-8")
    try:
        crawled = crawl_local([p["url"] for p in pages])
        (PUB / "llms-full.txt").write_text(G.gen_llms_full(c, crawled), encoding="utf-8")
    except Exception as ex:  # noqa: BLE001
        warn(f"llms-full.txt не обновлён: {ex}")


def crawl_local(urls: list[str]) -> list[dict]:
    """Text of every page for llms-full.txt, read through a throwaway local server (same parser as the audit)."""
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a, **k):
            pass
    handler = functools.partial(Quiet, directory=str(PUB))
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as srv:
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        out = []
        real_fetch = G.fetch
        G.fetch = getattr(G, "_orig_fetch", real_fetch)
        try:
            for u in urls:
                r = G.fetch(f"http://127.0.0.1:{port}{u}")
                if not r.ok:
                    continue
                # the cookie notice is on every page: keep it out of the text written for AI crawlers
                p = G.parse_html(re.sub(r"<!--ft:(gtm|gclk)-->.*?<!--/ft:\1-->", "", r.text, flags=re.S))
                out.append({"url": SITE + u, "title": (p.title or u).strip(), "text": p.text[:20000]})
        finally:
            G.fetch = real_fetch
            srv.shutdown()
    return out


# ─── header + footer: link to the blog only when there are articles ──────────
def blog_link(on: bool) -> None:
    """«Blog» in the header menu (before «Ayuda») and in the footer links. Safe to run on every build."""
    link = f'<a href="{BLOG}">Blog</a>'
    head_re = re.compile(r'(<nav class="nav" aria-label="Principal">(?:(?!</nav>).)*?)(\n([ \t]*)<a href="/?#preguntas">Ayuda</a>)', re.S)
    head_old = re.compile(r'\n[ \t]*' + re.escape(link) + r'(?=\n[ \t]*<a href="/?#preguntas">Ayuda</a>)')
    foot = '<nav class="links" aria-label="Sobre FinTienda"><a href="/acerca-de/">Acerca de nosotros</a>'
    for f in PUB.rglob("*.html"):
        if "admin" in f.parts:
            continue
        s0 = f.read_text(encoding="utf-8")
        s1 = s0.replace('<a href="/guias/">Guías</a>', "")  # earlier name of the section
        s1 = s1.replace(link + '<a href="/metodologia/">Cómo revisamos los datos</a>', '<a href="/metodologia/">Cómo revisamos los datos</a>')
        s1 = head_old.sub("", s1).replace(foot + link, foot)
        if on:
            s1 = head_re.sub(lambda m: m.group(1) + "\n" + m.group(3) + link + m.group(2), s1, count=1)
            s1 = s1.replace(foot, foot + link, 1)
        if s1 != s0:
            f.write_text(s1, encoding="utf-8")


# ─── measurement: Google Tag Manager, switched on in the admin («Настройки сайта») ─────────────
# The button switches measurement off for this browser (same flag as the cookie notice) and deletes the kept ad click id.
MED_BTN = """  <p><button type="button" class="linkbtn" id="med-btn" hidden>Desactivar la medición y la publicidad en este navegador</button> <span id="med-txt" role="status"></span></p>
  <script>(function(){var b=document.getElementById("med-btn"),t=document.getElementById("med-txt");if(!b||!t)return;
var off=function(){try{return localStorage.getItem("ft_medicion")==="no"}catch(e){return false}};
var paint=function(){var o=off();b.textContent=o?"Volver a activar la medición y la publicidad":"Desactivar la medición y la publicidad en este navegador";t.textContent=o?"Desactivadas en este navegador.":"";b.hidden=false};
var limpiar=function(){try{var h=location.hostname.replace(/^www\\./,"");document.cookie.split(";").forEach(function(c){var n=c.split("=")[0].trim();if(!/^_(ga|gcl|gac)/.test(n))return;["",";domain="+h,";domain=."+h].forEach(function(d){document.cookie=n+"=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/"+d})})}catch(e){}};
b.onclick=function(){try{if(off()){localStorage.removeItem("ft_medicion");localStorage.setItem("ft_cookies","ok")}else{localStorage.setItem("ft_medicion","no");localStorage.setItem("ft_cookies","no");localStorage.removeItem("ft_gclk");limpiar()}}catch(e){}
var c=document.getElementById("cookie");if(c)c.hidden=true;paint()};
paint()})();</script>"""
# Google Ads click id kept until the application result (GCLK_HEAD, netlify/lib/ads.mjs): in both texts, the script runs either way.
GCLK_TXT = ('  <p>Si llegaste desde un anuncio de Google, guardamos el identificador de ese clic (gclid, gbraid o wbraid) en tu '
            'navegador hasta por 90 días y, cuando continúas a la empresa, en nuestros registros junto con tu solicitud o con un número '
            'de referencia aleatorio, hasta conocer el resultado de tu solicitud y como máximo durante los plazos de la sección 6. Si la '
            'empresa aprueba tu solicitud, informamos a Google solo ese identificador, la fecha y hora de la aprobación y, en su caso, el '
            'valor de la conversión, sin tu nombre ni tus datos de contacto, para saber qué anuncios funcionan.</p>')
RASTREO_SIN = ('  <p>Este sitio lee los parámetros de la campaña por la que llegaste para atribuir tu visita. No usamos cookies publicitarias ni píxeles de redes sociales. Si en el futuro instalamos herramientas de analítica o publicidad, las describiremos aquí junto con la forma de deshabilitarlas.</p>\n'
               + GCLK_TXT + '\n  <p>Para desactivarlo en este navegador usa el botón de abajo.</p>\n' + MED_BTN)
# With GTM the notice describes what the container does: analytics, Google Ads conversions, remarketing by visits and
# enhanced conversions (hashed e-mail and phone of a submitted form). Google requires the remarketing sentences and the
# opt-out links in the privacy policy; the button switches measurement off for this browser (same flag as the cookie notice).
RASTREO_CON = """  <p>Este sitio lee los parámetros de la campaña por la que llegaste para atribuir tu visita. También usa cookies y tecnologías similares, propias y de terceros (por ejemplo, Google), para medir las visitas y los resultados de nuestra publicidad.</p>
  <p>Nos anunciamos con Google Ads. Google y otros proveedores muestran nuestros anuncios en sitios de internet y usan cookies o identificadores de tu dispositivo para mostrártelos con base en tus visitas anteriores a este sitio (remarketing). Las respuestas que das en los cuestionarios del sitio no se usan para mostrarte anuncios.</p>
  <p>Cuando envías un formulario, compartimos con Google tu correo electrónico y tu número de celular convertidos en un código irreversible (hash SHA-256), para saber cuántas solicitudes provienen de nuestros anuncios. Google los trata por nuestra cuenta para darnos ese servicio de medición y no los comparte con otros anunciantes.</p>
""" + GCLK_TXT + """
  <p>Nada de esto es necesario para tu solicitud y el sitio funciona igual sin ello. Para desactivarlo en este navegador usa el botón de abajo o la opción «No medir mi visita» del aviso de cookies. También puedes desactivar los anuncios personalizados de Google en la <a href="https://www.google.com/settings/ads" rel="noopener">Configuración de anuncios de Google</a> y los de otros proveedores en la <a href="https://www.networkadvertising.org/managing/opt_out.asp" rel="noopener">página de exclusión de la Network Advertising Initiative</a>.</p>
""" + MED_BTN
PUBLICIDAD_CON = ('  <p>Medición y publicidad. Tampoco son necesarias para tu solicitud dos finalidades más: medir los resultados de nuestra '
                  'publicidad y mostrarte anuncios de FinTienda en otros sitios. En la sección 7 explicamos cómo funcionan y cómo desactivarlas.</p>')
# parts of the privacy notice that depend on measurement: [[name]] in the text -> (text with GTM, text without it)
BLOQUES = {"rastreo": (RASTREO_CON, RASTREO_SIN), "publicidad": (PUBLICIDAD_CON, "")}
# On every page, with or without GTM: Google Ads click ids (gclid, gbraid, wbraid) of the landing URL are kept on the device
# (localStorage ft_gclk, newest wins, 90 days) so that an approved application can be reported to Google Ads as an offline
# conversion (netlify/lib/ads.mjs); links to /go/ get them on click. Nothing is kept, and what was kept is deleted, when
# the visitor switched measurement off. window.ftGclk(ids) → the ids to use: the URL's, else the kept ones, {} if off.
GCLK_HEAD = r"""<!--ft:gclk--><script>(function(w,d){var K="ft_gclk",N=["gclid","gbraid","wbraid"],R=/^[A-Za-z0-9_-]{1,200}$/;
var st=function(){try{return w.localStorage}catch(e){return null}},off=function(){var s=st();try{return !s||s.getItem("ft_medicion")==="no"}catch(e){return true}};
var pick=function(o){var r={},n=0;N.forEach(function(k){var v=o&&o[k];if(v&&R.test(v)){r[k]=v;n++}});return n?r:null};
var kept=function(){var s=st();try{var v=JSON.parse(s.getItem(K)||"null");if(v&&Date.now()-v.t<7776e6)return pick(v);s.removeItem(K)}catch(e){}return null};
w.ftGclk=function(u){if(off()){try{st().removeItem(K)}catch(e){}return {}}return pick(u)||kept()||{}};
try{if(off())st()&&st().removeItem(K);else{var q=new URLSearchParams(location.search),u={};N.forEach(function(k){u[k]=q.get(k)});u=pick(u);if(u){u.t=Date.now();st().setItem(K,JSON.stringify(u))}else kept()}}catch(e){}
d.addEventListener("click",function(ev){var a=ev.target.closest&&ev.target.closest("a[href]");if(!a)return;try{var l=new URL(a.href,location.href);
if(l.origin!==location.origin||!/^\/go\//.test(l.pathname)||N.some(function(k){return l.searchParams.get(k)}))return;
var g=w.ftGclk({});N.forEach(function(k){if(g[k])l.searchParams.set(k,g[k])});if(N.some(function(k){return g[k]}))a.href=l.toString()}catch(e){}},true);
})(window,document);</script><!--/ft:gclk-->"""
# A visitor who switched measurement off: no container, and the first-party cookies Google's tags left before are removed
# on every page (the analytics tag rewrites its session cookie when the page where the choice was made is closed).
# No container either outside the site's own domain (Lighthouse in GitHub Actions opens public/ on localhost, deploy
# previews live on netlify.app) or in automated browsers (navigator.webdriver): they showed up in GA4 as visitors from
# US data centers. ?interno=1 marks this browser as the team's own (localStorage ft_interno; ?interno=0 removes the mark;
# the parameter leaves the address bar). In a marked browser the snippet queues gtag('set', {traffic_type: 'internal'})
# before the container: every GA4 request then carries tt=internal and GA4's «Internal Traffic» data filter keeps those
# visits out of the reports. (A traffic_type set at config level in the GTM Google tag never reached the requests —
# checked on 17 Dec 2026 — so the label is set here; the plain push is for the container's data layer variable.)
GTM_HEAD = ("<!--ft:gtm--><script>(function(w,d,s,l,i){var ls=null;try{ls=w.localStorage}catch(e){}"
            "try{var u=new URL(location.href),q=u.searchParams.get('interno');if(q!==null){if(q==='0')ls.removeItem('ft_interno');"
            "else ls.setItem('ft_interno','1');u.searchParams.delete('interno');history.replaceState(history.state,'',u.pathname+u.search+u.hash)}}catch(e){}"
            "try{if(ls.getItem('ft_medicion')==='no'){"
            "var h=location.hostname.replace(/^www\\./,'');d.cookie.split(';').forEach(function(c){var n=c.split('=')[0].trim();"
            "if(/^_(ga|gcl|gac)/.test(n))['',';domain='+h,';domain=.'+h].forEach(function(x){d.cookie=n+'=;expires=Thu, 01 Jan 1970 00:00:00 GMT;path=/'+x})});"
            "return}}catch(e){}"
            "if(!/(^|\\.)%(host)s$/.test(location.hostname)||navigator.webdriver)return;"
            "w[l]=w[l]||[];try{if(ls.getItem('ft_interno')==='1'){w[l].push({traffic_type:'internal'});"
            "w[l].push(function(){return arguments}('set',{traffic_type:'internal'}))}}catch(e){}"
            "w[l].push({'gtm.start':new Date().getTime(),event:'gtm.js'});var f=d.getElementsByTagName(s)[0],"
            "j=d.createElement(s);j.async=true;j.src='https://www.googletagmanager.com/gtm.js?id='+i;f.parentNode.insertBefore(j,f);"
            "})(window,document,'script','dataLayer','%(id)s');</script><!--/ft:gtm-->")
GTM_BODY = """<!--ft:gtm--><div class="cookie" id="cookie" hidden role="region" aria-label="Aviso de cookies">
  <p>Usamos cookies para medir las visitas y para mostrar y medir nuestra publicidad. Detalles en el <a href="/privacidad/">Aviso de Privacidad</a>.</p>
  <div><button type="button" class="btn" id="ck-ok">Entendido</button><button type="button" class="linkbtn" id="ck-no">No medir mi visita</button></div>
</div>
<script>(function(){var c=document.getElementById("cookie"),get=function(k){try{return localStorage.getItem(k)}catch(e){return "x"}},set=function(k,v){try{localStorage.setItem(k,v)}catch(e){}};
if(get("ft_cookies"))return;c.hidden=false;
document.getElementById("ck-ok").onclick=function(){set("ft_cookies","ok");c.hidden=true};
document.getElementById("ck-no").onclick=function(){set("ft_cookies","no");set("ft_medicion","no");try{localStorage.removeItem("ft_gclk")}catch(e){}c.hidden=true};})();</script><!--/ft:gtm-->
"""


# Clicks towards an offer on pages that have no script of their own (hubs, lists, the finder, articles): the same
# offer_click event the company pages and the home page send, so GTM/GA4 need no new trigger. offer = the company slug,
# cta = the placement (data-cta, or "texto" for a plain link to a company page inside <main>), mode = "lista".
# Pages whose own script already sends offer_click are left alone — the event must not fire twice.
TRK_BODY = ("""<!--ft:trk--><script>(function(){document.addEventListener("click",function(ev){var a=ev.target.closest&&ev.target.closest("a");if(!a)return;"""
            """var o=a.getAttribute("data-offer"),c=a.getAttribute("data-cta")||"";if(!o){var m=/^\\/emisores\\/([a-z0-9-]+)\\/(?:#.*)?$/.exec(a.getAttribute("href")||"");"""
            """if(!m||!a.closest("main")||a.closest("nav"))return;o=m[1];c="texto"}"""
            """(window.dataLayer=window.dataLayer||[]).push({event:"offer_click",offer:o,cta:c,angle:"",mode:"lista"})},true)})();</script><!--/ft:trk-->
""")


def measurement(gtm: str) -> None:
    """Put the GTM container and the cookie notice on every page, or take them off when the ID is empty; the Google Ads
    click id script (GCLK_HEAD) goes on every page either way."""
    gtm = gtm.strip()
    if gtm and not re.fullmatch(r"GTM-[A-Z0-9]{4,12}", gtm):
        warn(f"Настройки сайта: «{gtm}» не похоже на ID контейнера GTM (GTM-XXXXXXX) — счётчики не подключены")
        gtm = ""
    # the site's host as a JavaScript regex (www and other subdomains match too)
    head = GTM_HEAD % {"host": re.escape(urllib.parse.urlparse(SITE).hostname or "fintienda.mx"), "id": gtm}
    for f in PUB.rglob("*.html"):
        if "admin" in f.parts:
            continue
        s0 = f.read_text(encoding="utf-8")
        s1 = re.sub(r"<!--ft:(gtm|gclk|trk)-->.*?<!--/ft:\1-->\n?", "", s0, flags=re.S)
        s1 = s1.replace("<head>", "<head>\n" + GCLK_HEAD, 1)
        if gtm:
            if "offer_click" not in s1 and ("data-offer=" in s1 or 'href="/emisores/' in s1):
                s1 = s1.replace("</body>", TRK_BODY + "</body>", 1)
            s1 = s1.replace("<head>", "<head>\n" + head, 1).replace("</body>", GTM_BODY + "</body>", 1)
        for k, (con, sin) in BLOQUES.items():
            s1 = re.sub(rf"(<!--ft:{k}-->\n).*?(\n<!--/ft:{k}-->)", lambda m, x=(con if gtm else sin): m.group(1) + x + m.group(2), s1, flags=re.S)
        if s1 != s0:
            f.write_text(s1, encoding="utf-8")


# ─── IndexNow: Bing (and Yandex, Seznam, Naver) hear about new and changed pages as soon as a deploy is published ──────
# ChatGPT search relies on Bing's index; Google doesn't use IndexNow, it reads the sitemap. The build compares the new
# sitemap with the one live now and writes the new and changed URLs to public/indexnow.json; after each successful
# production deploy netlify/functions/deploy-succeeded.mjs sends that list. The key is public by design: IndexNow checks
# that https://fintienda.mx/<key>.txt contains it. The function holds the same key.
INDEXNOW_KEY = "c61d9f3dc02b4a25874f4652d1bd75ff"


def sitemap_urls(xml: str) -> dict:
    """<loc> → <lastmod> ("" when absent) of every <url> in a sitemap."""
    out = {}
    for block in re.findall(r"<url>(.*?)</url>", xml, flags=re.S):
        loc = re.search(r"<loc>\s*(.*?)\s*</loc>", block, flags=re.S)
        if loc:
            mod = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", block, flags=re.S)
            out[html.unescape(loc.group(1))] = mod.group(1) if mod else ""
    return out


def indexnow() -> None:
    """public/<key>.txt and public/indexnow.json: the URLs that are new or whose <lastmod> changed against the live sitemap.
    Live sitemap unreadable or empty → empty list (better to send nothing than every page)."""
    (PUB / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY, encoding="utf-8")
    new = sitemap_urls((PUB / "sitemap.xml").read_text(encoding="utf-8"))
    urls: list[str] = []
    try:
        req = urllib.request.Request(SITE + "/sitemap.xml", headers={"User-Agent": "FinTienda-build", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=10) as r:
            live = sitemap_urls(r.read().decode("utf-8", "replace"))
        if live:
            urls = [u for u, m in new.items() if live.get(u) != m]
    except Exception as ex:  # noqa: BLE001
        print(f"  · IndexNow: живой sitemap не прочитан ({type(ex).__name__}) — в этот раз поисковикам ничего не отправится")
    (PUB / "indexnow.json").write_text(json.dumps({"urls": urls}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"  ✓ IndexNow: новых и изменённых страниц {len(urls)}")


def static_pages() -> None:
    """content/paginas/<slug>.md (admin: «Служебные страницы») → the text of public/<slug>/index.html between the
    <!--cms:cuerpo--> markers, plus its heading, lead, date and the draft banner. The page frame stays hand-made."""
    src = CONTENT / "paginas"
    for f in (sorted(src.glob("*.md")) if src.is_dir() else []):
        try:
            meta, body = yaml_frontmatter(f.read_text(encoding="utf-8"))
            target = PUB / f.stem / "index.html"
            if not target.exists():
                t = str(meta.get("title") or f.stem)
                page(f"/{f.stem}/", f"{t} · FinTienda", str(meta.get("description") or meta.get("lead") or t)[:165], f"""<main>
  <section class="page-hero">
    <div class="wrap">
      <nav class="crumbs" aria-label="Ruta"><a href="/">Inicio</a><span aria-hidden="true">/</span><span aria-current="page">{e(t)}</span></nav>
      <h1>{e(t)}</h1>
      <p class="lead">{fmt(meta.get("lead") or "")}</p>
      <p class="meta">Última actualización: {fecha(str(meta.get("actualizado") or TODAY)[:10])}</p>
    </div>
  </section>
  <hr class="divider">
  <section class="sec">
    <div class="wrap"><div class="prose">
<!--cms:cuerpo-->
<!--/cms:cuerpo-->
    </div></div>
  </section>
</main>""", "index, follow, max-image-preview:large, max-snippet:-1",
                     [ORG, WEBSITE, {"@type": "WebPage", "@id": f"{SITE}/{f.stem}/", "url": f"{SITE}/{f.stem}/", "name": t, "inLanguage": "es-MX",
                                     "isPartOf": {"@id": f"{SITE}/#website"}}, crumbs_ld([("Inicio", "/"), (t, f"/{f.stem}/")])])
            doc = target.read_text(encoding="utf-8")
            if "<!--cms:cuerpo-->" not in doc:
                warn(f"paginas/{f.name}: на странице /{f.stem}/ нет метки <!--cms:cuerpo--> — текст не обновлён")
                continue
            inner = G.md_to_html(md_body(body))
            for k, (_con, sin) in BLOQUES.items():   # measurement() puts the right text between the markers
                inner = inner.replace(f"<p>[[{k}]]</p>", f"<!--ft:{k}-->\n{sin}\n<!--/ft:{k}-->")
            doc = put(doc, "cuerpo", inner)
            if meta.get("title"):
                doc = re.sub(r"<h1>.*?</h1>", lambda m: f"<h1>{fmt(meta['title'])}</h1>", doc, count=1, flags=re.S)
            if meta.get("lead"):
                doc = re.sub(r'(<p class="lead">).*?(</p>)', lambda m: m.group(1) + fmt(meta["lead"]) + m.group(2), doc, count=1, flags=re.S)
            if meta.get("actualizado"):
                doc = re.sub(r'(<p class="meta">Última actualización: ).*?(</p>)',
                             lambda m: m.group(1) + fecha(str(meta["actualizado"])[:10]) + m.group(2), doc, count=1)
            if "<!--cms:borrador-->" in doc:
                draft = str(meta.get("borrador", "")).lower() in ("true", "yes", "1")
                doc = put(doc, "borrador", '  <div class="draft">BORRADOR para revisión legal.</div>' if draft else "")
            target.write_text(doc, encoding="utf-8")
        except Exception as ex:  # noqa: BLE001
            warn(f"paginas/{f.name}: страница не обновлена ({type(ex).__name__}: {ex})")


def load_settings() -> dict:
    try:
        return json.loads((CONTENT / "ajustes.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def blog_teaser() -> str:
    """Latest articles on the home page (between <!--cms:blog--> markers)."""
    live = sorted([a for a in ARTICLES if not a["noindex"]], key=lambda a: a.get("date", ""), reverse=True)[:3]
    if not live:
        return ""
    items = "".join(f'<li><a href="{e(a["url"])}"><b>{e(a["title"])}</b><span>{e(a["description"])}</span>'
                    f'<small>{fecha(a.get("date", ""))}</small></a></li>' for a in live)
    return f"""<section class="sec white" id="blog" aria-labelledby="blog-title">
    <div class="wrap">
      <div class="list-head"><h2 id="blog-title">Del blog</h2><p><a href="{BLOG}">Ver todos los artículos</a></p></div>
      <ul class="posts">{items}</ul>
    </div>
  </section>"""


TIPO_RU = {"tarjeta": "карта", "prestamo": "займ", "cuenta": "счёт"}


def status_page(entries: list[dict]) -> None:
    """/admin/estado/: what the last build put on the site and what needs attention — the admin's answer to
    «I pressed Publish, what happened?». Rebuilt on every deploy."""
    e = html.escape
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=-6)))  # Ciudad de México: UTC−6 all year since 2022
    commit = os.environ.get("COMMIT_REF", "")[:7]
    li = lambda xs: "".join(f"<li>{x}</li>" for x in xs) or "<li class=muted>—</li>"  # noqa: E731
    on = [o for o in entries if o["publicar"]]
    off = [o for o in entries if not o["publicar"]]
    cards = [f'<a href="{e(o["pagina"] or "/emisores/" + o["slug"] + "/")}">{e(o.get("marca", o["slug"]))}</a> '
             f'<span class=muted>{TIPO_RU.get(o["tipo"], o["tipo"])}'
             + ("" if (o.get("tracking_url") or o["pagina"] or integration(o["slug"])) else " · без трекинг-ссылки")
             + (" · интеграция по API" if integration(o["slug"]) else "")
             + {"no": " · без формы", "ab": " · A/B: форма у половины"}.get(form_mode(o), "") + "</span>" for o in on]
    hidden = [f'{e(o.get("marca", o["slug"]))} <span class=muted>{e(o.get("_motivo") or "выключено «Показывать на сайте»")}</span>'
              for o in off]
    arts = []
    for name, a in sorted(ART_REPORT.items(), key=lambda kv: kv[1].get("estado") != "noindex"):
        head = f'<a href="{e(a["url"])}">{e(a["title"])}</a>' if a.get("url") else e(a["title"])
        st = a["estado"] + (f' · оценка {a["score"]:g}' if "score" in a else "")
        more = ""
        if a["estado"] == "noindex":
            more = f'<p class=muted>Ниже {CFG.get("article_min_score", 70)}: страница есть, но с noindex — в Google, sitemap и llms.txt не попадёт.</p>'
        if a.get("motivo"):
            more += f"<p>{e(a['motivo'])}</p>"
        if a.get("fixes") and a["estado"] != "черновик":
            more += "<details><summary>Что исправить</summary><ol>" + "".join(f"<li>{e(x)}</li>" for x in a["fixes"]) + "</ol></details>"
        arts.append(f"<b>{head}</b> <span class=tag>{e(st)}</span> <small class=muted>{e(name)}</small>{more}")
    page = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>Статус сайта · FinTienda</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<style>
body{{font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:#1d2a26;background:#f5f7f6;margin:0}}
main{{max-width:44rem;margin:0 auto;padding:20px 16px 48px}}
h1{{font-size:24px;margin:8px 0 4px}}h2{{font-size:18px;margin:28px 0 8px}}
ul,ol{{padding-left:20px}}li{{margin:6px 0}}a{{color:#0b6b57}}
.muted{{color:#5d6b66}}.tag{{display:inline-block;font-size:13px;padding:1px 8px;border-radius:10px;background:#e3ece8}}
.box{{background:#fff;border:1px solid #dfe6e3;border-radius:12px;padding:12px 16px 12px 34px}}
.warn li{{color:#7a3d00}}details{{margin-top:4px}}summary{{cursor:pointer;color:#0b6b57}}
</style></head><body><main>
<h1>Статус сайта</h1>
<p class=muted>Последняя сборка: {now:%d.%m.%Y %H:%M} по Мехико{f" · коммит {e(commit)}" if commit else ""}.
Опубликовали в админке, а время старое — сборка ещё идёт: обновите страницу через минуту.</p>
<p><a href="/admin/">← в админку</a> · <a href="/">открыть сайт</a> · <a href="/admin/llamadas/">звонки и проверка подключений</a></p>
<p class=muted>Вход в админку: {e({"github": "через GitHub", "identity": "по e-mail (Netlify Identity)"}.get(ACCESS["modo"], "—"))}{f" · репозиторий {e(ACCESS['repo'])}" if ACCESS["repo"] else ""}{f" · {e(ACCESS['nota'])}" if ACCESS["nota"] else ""}.</p>
<h2>Требует внимания ({len(WARN)})</h2>
<ul class="box warn">{li(e(w) for w in WARN)}</ul>
<h2>Карточки на сайте ({len(on)})</h2>
<ul class=box>{li(cards)}</ul>
<h2>Скрытые карточки ({len(off)})</h2>
<ul class=box>{li(hidden)}</ul>
<h2>Статьи ({len(ART_REPORT)})</h2>
<ul class=box>{li(arts)}</ul>
</main></body></html>
"""
    d = PUB / "admin" / "estado"
    d.mkdir(parents=True, exist_ok=True)
    (d / "index.html").write_text(page, encoding="utf-8")


ACCESS = {"modo": "", "repo": "", "nota": ""}


def admin_access() -> None:
    """How editors sign in to /admin/ (public/admin/config.yml and the widget in public/admin/index.html).

    CMS_ACCESO=github (default): Decap talks to GitHub directly; the sign-in goes through the GitHub OAuth app
        installed in Netlify (Project configuration → Security → OAuth). Editors need a GitHub account with
        write access to the repository.
    CMS_ACCESO=identity: Netlify Identity (e-mail invitations) + Git Gateway. Git Gateway is deprecated by
        Netlify: it keeps working where it is already enabled, new set-ups are not recommended.
    The repository and the site address come from Netlify's own build variables (REPOSITORY_URL, BRANCH, URL);
    in a local build the files stay as they are.
    """
    mode = (os.environ.get("CMS_ACCESO") or "github").strip().lower()
    if mode not in ("github", "identity"):
        warn(f"CMS_ACCESO={mode}: не понимаю; допустимо github или identity. Использую github")
        mode = "github"
    m = re.search(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", os.environ.get("REPOSITORY_URL", ""))
    repo = f"{m.group(1)}/{m.group(2)}" if m else ""
    branch = os.environ.get("BRANCH", "").strip() if os.environ.get("CONTEXT", "") == "production" else ""
    site = (os.environ.get("URL") or "").strip().rstrip("/")
    ACCESS.update(modo=mode, repo=repo)
    cfg, idx = PUB / "admin" / "config.yml", PUB / "admin" / "index.html"
    if not os.environ.get("NETLIFY") and not os.environ.get("REPOSITORY_URL"):
        ACCESS["nota"] = "локальная сборка: вход в админку не настраивался"
        return
    doc = cfg.read_text(encoding="utf-8")
    block = re.search(r"^backend:\n(?:[ \t]+.*\n|\n)*?(?=[ \t]+commit_messages:)", doc, flags=re.M)
    if not block:
        warn("admin/config.yml: не найден блок backend — вход в админку не настроен")
        return
    if mode == "github":
        if not repo:
            warn("Вход в админку через GitHub: Netlify не сообщил репозиторий (REPOSITORY_URL). Сайт должен быть подключён к GitHub")
        new = f"backend:\n  name: github\n  repo: {repo or 'OWNER/REPO'}\n  branch: {branch or 'main'}\n"
    else:
        new = f"backend:\n  name: git-gateway\n  branch: {branch or 'main'}\n"
    doc = doc[:block.start()] + new + doc[block.end():]
    if site.startswith("https://"):
        doc = re.sub(r"^site_url: .*$", f"site_url: {site}", doc, count=1, flags=re.M)
        doc = re.sub(r"^display_url: .*$", f"display_url: {site}", doc, count=1, flags=re.M)
    cfg.write_text(doc, encoding="utf-8")
    page = idx.read_text(encoding="utf-8")
    a, b = "<!--acceso-->", "<!--/acceso-->"
    if a in page and b in page:
        widget = '<script src="https://identity.netlify.com/v1/netlify-identity-widget.js"></script>' if mode == "identity" else ""
        page = page[:page.index(a) + len(a)] + widget + page[page.index(b):]
        idx.write_text(page, encoding="utf-8")
    else:
        warn("admin/index.html: нет меток <!--acceso--> — виджет входа не переключён")


def main() -> int:
    os.chdir(ROOT)
    G._orig_fetch = G.fetch
    print("FinTienda: сборка сайта из content/")
    SETTINGS.clear()
    SETTINGS.update(load_settings())
    entries = load_entries()
    po = load_portada()
    by_slug = {o["slug"]: o for o in entries}
    plan_hubs(entries)
    made = []
    for o in entries:
        if o["publicar"] and not o["pagina"]:
            try:
                product_page(o, by_slug)
                made.append(o["slug"])
            except Exception as ex:  # noqa: BLE001
                warn(f"{o['slug']}: страница не собрана ({type(ex).__name__}: {ex})")
                o["publicar"], o["_motivo"] = False, f"ошибка сборки страницы: {ex}"
    gone = clean_generated(set(made))
    check_sources(entries)
    try:
        selection_pages(entries)
    except Exception as ex:  # noqa: BLE001
        SELECCIONES.clear()
        warn(f"подборки не собраны: {type(ex).__name__}: {ex}")
    hub(entries)
    try:
        live_articles = articles()
    except Exception as ex:  # noqa: BLE001
        warn(f"статьи не собраны: {type(ex).__name__}: {ex}")
        live_articles = []
    finder = finder_page(entries)
    try:
        product_hubs(entries)
    except Exception as ex:  # noqa: BLE001
        # the breadcrumbs, the menu and the home page already point to the hubs: a silent failure would leave stale hub pages online
        print(f"ОШИБКА: хабы по продуктам не собраны: {type(ex).__name__}: {ex}", file=sys.stderr)
        return 1
    related_blocks(entries)
    try:
        article_catalog(entries)
    except Exception as ex:  # noqa: BLE001
        warn(f"блоки ссылок на каталог в статьях не собраны: {type(ex).__name__}: {ex}")
    home(entries, po)
    redirects_cleanup()
    ofertas_module(entries)
    static_pages()
    blog_link(bool(live_articles))
    foot_links()
    hub_foot()
    hub_nav()
    measurement(str(load_settings().get("gtm_id") or ""))
    seo_files(entries, po)
    if not STAGING:
        indexnow()
    admin_access()
    version_css()
    status_page(entries)
    pub = [o["slug"] for o in entries if o["publicar"]]
    print(f"  ✓ карточек на сайте: {len(pub)} ({', '.join(pub)})")
    print(f"  ✓ страниц компаний: {len(made)}" + (f"; удалены старые: {', '.join(gone)}" if gone else ""))
    print(f"  ✓ статей в индексе: {len(live_articles)}")
    steer = [o["slug"] for o in entries if o["publicar"] and not o["pagina"] and steer_target(o, by_slug)]
    print(f"  ✓ страниц чужих брендов, ведущих на клиента: {len(steer)}" + (f" ({', '.join(steer)})" if steer else ""))
    print("  ✓ подборок: " + ("; ".join(f"{x['url']} — {x['n']} {x.get('unidad') or 'карт'}" + ("" if x["index"] else f", закрыта от поиска (нужно {SEL_MIN}+)") for x in SELECCIONES) or "нет"))
    print("  ✓ хабов: " + ("; ".join(f"{x['url']} — {x['n']}" + ("" if x["index"] else ", закрыт от поиска") for x in HUB_PAGES) or "нет")
          + ("; выключены: " + ", ".join(HUB_OFF) if HUB_OFF else ""))
    print(f"  ✓ подбор карты: {'есть' if finder else 'нет (нужно 3+ карты с отметками «Кому подходит»)'}")
    if WARN:
        print(f"Готово с замечаниями: {len(WARN)}")
    else:
        print("Готово.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
