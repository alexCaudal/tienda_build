#!/usr/bin/env python3
"""
geo_seo.py — аудит и настройка SEO + GEO (Generative Engine Optimization) для сайта.

Только стандартная библиотека Python 3.9+, без внешних зависимостей.
Не исполняет JavaScript, не отправляет никаких данных, кроме обычных GET-запросов
к проверяемому сайту.

Команды:
  audit    <url|file.html>        — аудит, оценка 0–100 и список исправлений
  init     [--from <url|file>]    — создать site.json (шаблон или предзаполненный)
  generate --config site.json     — robots.txt, sitemap.xml, llms.txt, llms-full.txt,
                                    JSON-LD и <head>-сниппет
  inject   <file.html> --config   — дописать недостающие мета-теги и JSON-LD в HTML
                                    (пишет НОВЫЙ файл, оригинал не трогает)
  crawl    <url>                  — обойти сайт (тот же домен, с учётом robots.txt)
  article-new <file.md>           — шаблон статьи с frontmatter
  article  <file.md> --config     — проверить статью по правилам GEO (0–100) и собрать
                                    HTML со схемой Article + FAQPage + Breadcrumb;
                                    --kit dir добавит её в sitemap.xml и llms.txt;
                                    оформление сайта берётся автоматически (шапка, футер,
                                    CSS, классы, цвета); ниже порога качества — noindex;
                                    почти-дубли заголовков не собираются
  blog     --articles dir         — все статьи + страница-список /blog/ с перелинковкой
  pseo plan|brief|build --data    — массовые страницы из таблицы продуктов: план с
                                    оценкой качества, брифы с [TEXTO], сборка порциями
                                    (--limit) в стиле сайта, sitemap-pseo.xml
                                    (статьи пишет Claude/автор — скрипт тексты не пишет)

Примеры:
  python3 geo_seo.py audit https://example.com --format md --out report.md
  python3 geo_seo.py audit index.html --base-url https://example.com
  python3 geo_seo.py init --from https://example.com
  python3 geo_seo.py generate --config site.json --out public/ --crawl
  python3 geo_seo.py inject index.html --config site.json
  python3 geo_seo.py audit https://example.com --fail-under 70   # для CI
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path

VERSION = "1.4.0"
USER_AGENT = f"Mozilla/5.0 (compatible; geo-seo-audit/{VERSION})"
MAX_BYTES = 5 * 1024 * 1024
TIMEOUT = 20

# ─── AI-краулеры (актуально на конец 2026) ────────────────────────────────────
# training — сбор данных для обучения моделей
# search   — индекс для ИИ-поиска: именно они дают цитирования в ответах
# user     — разовые запросы по просьбе пользователя
AI_BOTS = {
    "training": {
        "GPTBot": "OpenAI — обучение",
        "ClaudeBot": "Anthropic — обучение",
        "Google-Extended": "Google — Gemini/обучение (токен robots.txt)",
        "Applebot-Extended": "Apple — обучение",
        "meta-externalagent": "Meta — обучение",
        "CCBot": "Common Crawl",
        "Bytespider": "ByteDance",
        "Amazonbot": "Amazon",
    },
    "search": {
        "OAI-SearchBot": "ChatGPT Search",
        "Claude-SearchBot": "Claude search",
        "PerplexityBot": "Perplexity",
        "Googlebot": "Google Search + AI Overviews",
        "Bingbot": "Bing + Copilot",
        "Applebot": "Apple / Siri / Spotlight",
        "DuckAssistBot": "DuckDuckGo AI",
        "MistralAI-Index": "Mistral Le Chat",
    },
    "user": {
        "ChatGPT-User": "ChatGPT — по запросу пользователя",
        "Claude-User": "Claude — по запросу пользователя",
        "Perplexity-User": "Perplexity — по запросу пользователя",
    },
}
CITATION_BOTS = ["OAI-SearchBot", "Claude-SearchBot", "PerplexityBot", "Googlebot", "Bingbot"]

QUESTION_WORDS = re.compile(
    r"^\s*(how|what|why|when|where|which|who|can|do|does|is|are|should|"
    r"c[oó]mo|qu[eé]|por\s*qu[eé]|cu[aá]ndo|d[oó]nde|cu[aá]l|qui[eé]n|puedo|"
    r"как|что|почему|зачем|когда|где|какой|какая|какие|кто|можно|сколько)\b",
    re.I,
)
VISIBLE_DATE_RE = re.compile(
    r"(?i)(actualizad|revisad|verificad|última actualización|vigente al|updated|reviewed|last (?:updated|reviewed)|обновлен|проверен)[^.\n]{0,60}(19|20)\d{2}")
BYLINE_RE = re.compile(r"(?i)\b(escrito por|revisado por|redacción de|written by|reviewed by|автор:|проверил)\b")
DISCLOSURE_RE = re.compile(
    r"(?i)(c[oó]mo[- ]ganamos|c[oó]mo[- ]funciona|how[- ]we[- ]make[- ]money|advertiser[- ]disclosure|pol[ií]tica[- ]editorial|editorial[- ]policy"
    r"|metodolog|methodology|c[oó]mo[- ]revisamos|как[- ]мы[- ]зарабатываем|редакционная[- ]политика|методик)")
STAT_RE = re.compile(
    r"(\d[\d.,\s]*\s?(%|percent|por ciento|процент|x\b|k\b|m\b|mln|млн|тыс|usd|mxn|\$|€|₽|"
    r"years?|yrs|años|лет|года?|days?|días|дн)|[$€₽]\s?\d)",
    re.I,
)
ABOUT_RE = re.compile(r"(about|team|contact|nosotros|contacto|equipo|o-nas|kontakty|контакт|о-нас)", re.I)


# ─── HTTP ─────────────────────────────────────────────────────────────────────
@dataclass
class Resp:
    url: str
    status: int = 0
    headers: dict = field(default_factory=dict)
    text: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 and not self.error


def fetch(url: str, timeout: int = TIMEOUT) -> Resp:
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        return Resp(url, error="unsupported scheme")
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,text/plain,application/xml;q=0.9,*/*;q=0.5",
        "Accept-Encoding": "gzip",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(MAX_BYTES + 1)[:MAX_BYTES]
            headers = {k.lower(): v for k, v in r.headers.items()}
            if headers.get("content-encoding") == "gzip":
                raw = gzip.decompress(raw)
            charset = r.headers.get_content_charset() or "utf-8"
            return Resp(r.geturl(), r.status, headers, raw.decode(charset, "replace"))
    except urllib.error.HTTPError as e:
        return Resp(url, e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, error=f"HTTP {e.code}")
    except Exception as e:  # noqa: BLE001 — сеть может падать как угодно
        return Resp(url, error=f"{type(e).__name__}: {e}")


# ─── HTML-парсер ──────────────────────────────────────────────────────────────
class PageParser(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = ""
        self.title = ""
        self.metas: dict[str, str] = {}
        self.links: list[dict] = []
        self.headings: list[tuple[int, str]] = []
        self.images: list[dict] = []
        self.anchors: list[dict] = []
        self.jsonld_raw: list[str] = []
        self.paragraphs: list[str] = []
        self.text_parts: list[str] = []
        self.lists = self.tables = self.details = self.times = 0
        self.time_values: list[str] = []
        self._stack: list[str] = []
        self._skip = 0
        self._cap: str | None = None
        self._buf: list[str] = []
        self._in_title = False
        self._in_jsonld = False
        self._a: dict | None = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or a.get("http-equiv") or "").lower()
            if key:
                self.metas[key] = a.get("content", "")
            if "charset" in a:
                self.metas["charset"] = a["charset"]
        elif tag == "link":
            self.links.append(a)
        elif tag == "script" and "ld+json" in a.get("type", "").lower():
            self._in_jsonld = True
            self._buf = []
        elif tag == "img":
            self.images.append(a)
        elif tag == "a":
            self._a = {"href": a.get("href", ""), "rel": a.get("rel", ""), "text": ""}
        elif tag in ("ul", "ol"):
            self.lists += 1
        elif tag == "table":
            self.tables += 1
        elif tag == "details":
            self.details += 1
        elif tag in ("br", "hr"):
            if self._cap:
                self._buf.append(" ")
            self.text_parts.append(" ")
        elif tag == "time":
            self.times += 1
            if a.get("datetime"):
                self.time_values.append(a["datetime"])
        if tag in self.SKIP and tag != "head":
            self._skip += 1
        if re.fullmatch(r"h[1-6]|p", tag) and not self._skip:
            self._cap, self._buf = tag, []
        if tag not in ("meta", "link", "img", "br", "hr", "input", "source"):
            self._stack.append(tag)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._in_jsonld:
            self.jsonld_raw.append("".join(self._buf))
            self._in_jsonld = False
        elif tag == "a" and self._a is not None:
            self._a["text"] = self._a["text"].strip()
            self.anchors.append(self._a)
            self._a = None
        if tag in self.SKIP and tag != "head" and self._skip:
            self._skip -= 1
        if self._cap == tag:
            txt = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if tag == "p":
                if txt:
                    self.paragraphs.append(txt)
            else:
                self.headings.append((int(tag[1]), txt))
            self._cap = None
        if tag in self._stack:
            while self._stack and self._stack.pop() != tag:
                pass

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_jsonld:
            self._buf.append(data)
            return
        if self._skip:
            return
        if self._cap:
            self._buf.append(data)
        if self._a is not None:
            self._a["text"] += data
        self.text_parts.append(data)

    @property
    def text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self.text_parts)).strip()

    def jsonld(self) -> tuple[list[dict], list[str]]:
        """Возвращает (список объектов JSON-LD с развёрнутым @graph, ошибки парсинга)."""
        items, errors = [], []
        for raw in self.jsonld_raw:
            try:
                data = json.loads(raw.strip())
            except json.JSONDecodeError as e:
                errors.append(str(e))
                continue
            stack = data if isinstance(data, list) else [data]
            while stack:
                obj = stack.pop(0)
                if isinstance(obj, dict):
                    if "@graph" in obj:
                        stack.extend(obj["@graph"])
                    if "@type" in obj:
                        items.append(obj)
                elif isinstance(obj, list):
                    stack.extend(obj)
        return items, errors


def parse_html(text: str) -> PageParser:
    p = PageParser()
    try:
        p.feed(text)
        p.close()
    except Exception:  # noqa: BLE001 — кривой HTML не должен ронять аудит
        pass
    return p


def schema_types(items: list[dict]) -> set[str]:
    out = set()
    for it in items:
        t = it.get("@type")
        for x in (t if isinstance(t, list) else [t]):
            if isinstance(x, str):
                out.add(x)
    return out


# ─── robots.txt ───────────────────────────────────────────────────────────────
def robots_groups(text: str) -> dict[str, list[tuple[str, str]]]:
    """user-agent (lower) → [(allow|disallow, path)]"""
    groups: dict[str, list[tuple[str, str]]] = {}
    agents: list[str] = []
    last_was_rule = False
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        k, v = (s.strip() for s in line.split(":", 1))
        k = k.lower()
        if k == "user-agent":
            if last_was_rule:
                agents = []
            agents.append(v.lower())
            groups.setdefault(v.lower(), [])
            last_was_rule = False
        elif k in ("allow", "disallow"):
            for a in agents:
                groups[a].append((k, v))
            last_was_rule = True
    return groups


def bot_blocked_at_root(groups: dict, bot: str) -> bool:
    rules = groups.get(bot.lower())
    if rules is None:
        rules = groups.get("*", [])
    disallow_root = any(k == "disallow" and v == "/" for k, v in rules)
    allow_root = any(k == "allow" and v in ("/", "/*") for k, v in rules)
    return disallow_root and not allow_root


def robots_sitemaps(text: str) -> list[str]:
    return [l.split(":", 1)[1].strip() for l in text.splitlines() if l.lower().startswith("sitemap:")]


# ─── Сбор данных о сайте ──────────────────────────────────────────────────────
@dataclass
class Site:
    source: str
    base_url: str = ""
    page_url: str = ""
    is_remote: bool = False
    status: int = 0
    headers: dict = field(default_factory=dict)
    html: str = ""
    robots: str | None = None
    sitemap: str | None = None
    sitemap_url: str = ""
    llms: str | None = None
    llms_full: str | None = None


def load_site(source: str, base_url: str = "") -> Site:
    if re.match(r"https?://", source, re.I):
        r = fetch(source)
        if not r.ok and not r.text:
            sys.exit(f"Не удалось загрузить {source}: {r.error}")
        pu = urllib.parse.urlparse(r.url)
        base = f"{pu.scheme}://{pu.netloc}"
        s = Site(source, base, r.url, True, r.status, r.headers, r.text)
        rb = fetch(base + "/robots.txt")
        s.robots = rb.text if rb.ok else None
        candidates = (robots_sitemaps(s.robots) if s.robots else []) + [base + "/sitemap.xml", base + "/sitemap_index.xml"]
        for sm in candidates:
            smr = fetch(sm)
            if smr.ok and "<" in smr.text[:500]:
                s.sitemap, s.sitemap_url = smr.text, sm
                break
        for attr, path in (("llms", "/llms.txt"), ("llms_full", "/llms-full.txt")):
            lr = fetch(base + path)
            if lr.ok and not lr.text.lstrip().lower().startswith(("<!doctype", "<html")):
                setattr(s, attr, lr.text)
        return s

    p = Path(source)
    if not p.is_file():
        sys.exit(f"Файл не найден: {source}")
    s = Site(source, base_url.rstrip("/"), base_url or "", False, 200, {}, p.read_text("utf-8", "replace"))
    d = p.parent
    for attr, name in (("robots", "robots.txt"), ("sitemap", "sitemap.xml"), ("llms", "llms.txt"), ("llms_full", "llms-full.txt")):
        f = d / name
        if f.is_file():
            setattr(s, attr, f.read_text("utf-8", "replace"))
    return s


# ─── Проверки ─────────────────────────────────────────────────────────────────
@dataclass
class Check:
    id: str
    category: str
    title: str
    points: float
    max: float
    message: str = ""
    fix: str = ""

    @property
    def status(self) -> str:
        if self.points >= self.max:
            return "pass"
        return "warn" if self.points > 0 else "fail"


CATS = {
    "crawl": "Индексация и доступ ботов",
    "meta": "Мета-теги",
    "structure": "Структура контента",
    "schema": "Структурированные данные (JSON-LD)",
    "geo": "GEO — готовность к ИИ-цитированию",
}


def run_checks(s: Site) -> list[Check]:
    p = parse_html(s.html)
    items, ld_errors = p.jsonld()
    types = schema_types(items)
    m = p.metas
    out: list[Check] = []

    def add(id_, cat, title, pts, mx, msg="", fix=""):
        out.append(Check(id_, cat, title, round(max(0, min(pts, mx)), 1), mx, msg, fix))

    # ── Crawl (20) ──
    if s.is_remote:
        https = s.page_url.startswith("https://")
        add("https", "crawl", "HTTPS", 2 if https else 0, 2,
            "Сайт на HTTPS" if https else "Сайт без HTTPS", "Включите HTTPS и 301-редирект с http://")
    else:
        bu = s.base_url.startswith("https://")
        add("https", "crawl", "HTTPS (по --base-url)", 2 if bu else 0, 2,
            "base-url на https" if bu else "Не задан https --base-url", "Укажите --base-url https://ваш-домен")

    if s.robots is None:
        add("robots", "crawl", "robots.txt", 0, 3, "robots.txt не найден", "Сгенерируйте: geo_seo.py generate")
        add("robots_open", "crawl", "Сайт не закрыт для поисковиков", 3, 3, "Без robots.txt всё разрешено")
        add("ai_search_bots", "crawl", "Доступ ИИ-поисковых ботов", 3, 5,
            "Неявно разрешены (нет robots.txt)", "Явно разрешите OAI-SearchBot, Claude-SearchBot, PerplexityBot")
        groups = {}
    else:
        groups = robots_groups(s.robots)
        add("robots", "crawl", "robots.txt", 3, 3, "robots.txt найден")
        star_blocked = bot_blocked_at_root(groups, "*")
        add("robots_open", "crawl", "Сайт не закрыт для поисковиков", 0 if star_blocked else 3, 3,
            "User-agent: * Disallow: / — сайт закрыт!" if star_blocked else "Общий доступ открыт",
            "Уберите 'Disallow: /' для User-agent: *")
        blocked = [b for b in CITATION_BOTS if bot_blocked_at_root(groups, b)]
        explicit = [b for b in CITATION_BOTS if b.lower() in groups and not bot_blocked_at_root(groups, b)]
        pts = 5 * (len(CITATION_BOTS) - len(blocked)) / len(CITATION_BOTS)
        if not blocked and len(explicit) < 3:
            pts = 4
        add("ai_search_bots", "crawl", "Доступ ИИ-поисковых ботов", pts, 5,
            ("Заблокированы: " + ", ".join(blocked)) if blocked else f"Не заблокированы (явно разрешено: {len(explicit)})",
            "Разрешите поисковых ИИ-ботов — без них сайт не цитируют в ChatGPT/Perplexity/Claude" if blocked
            else "Добавьте явные Allow для OAI-SearchBot, Claude-SearchBot, PerplexityBot")

    has_sitemap = s.sitemap is not None
    sm_urls = len(re.findall(r"<loc>", s.sitemap or ""))
    add("sitemap", "crawl", "sitemap.xml", 3 if has_sitemap else 0, 3,
        f"Найден ({sm_urls} URL)" if has_sitemap else "sitemap.xml не найден", "Сгенерируйте sitemap.xml")
    in_robots = bool(s.robots and robots_sitemaps(s.robots))
    add("sitemap_in_robots", "crawl", "Sitemap указан в robots.txt", 1 if in_robots else 0, 1,
        "Есть строка Sitemap:" if in_robots else "Нет строки Sitemap: в robots.txt",
        "Добавьте 'Sitemap: https://домен/sitemap.xml' в robots.txt")

    robots_meta = (m.get("robots", "") + " " + s.headers.get("x-robots-tag", "")).lower()
    noindex = "noindex" in robots_meta
    add("indexable", "crawl", "Страница индексируется", 0 if noindex else 3, 3,
        "noindex — страница скрыта от поиска!" if noindex else "Нет noindex", "Уберите noindex")

    # ── Meta (20) ──
    t = re.sub(r"\s+", " ", p.title).strip()
    tl = len(t)
    add("title", "meta", "<title> 30–65 символов", 4 if 30 <= tl <= 65 else (2 if t else 0), 4,
        f"{tl} симв.: «{t[:80]}»" if t else "Нет <title>",
        "Сделайте заголовок 30–65 символов: ключевой запрос + бренд")
    d = m.get("description", "").strip()
    dl = len(d)
    add("description", "meta", "meta description 70–160 символов", 3 if 70 <= dl <= 165 else (1.5 if d else 0), 3,
        f"{dl} симв." if d else "Нет meta description",
        "Опишите страницу в 70–160 символах — это часто становится сниппетом и в ИИ-ответах")
    canon = next((l.get("href") for l in p.links if "canonical" in l.get("rel", "").lower()), "")
    add("canonical", "meta", "rel=canonical", 3 if canon else 0, 3,
        canon or "Нет canonical", '<link rel="canonical" href="https://домен/страница">')
    og_need = ["og:title", "og:description", "og:image", "og:url", "og:type"]
    og_have = [k for k in og_need if m.get(k)]
    add("open_graph", "meta", "Open Graph", 4 * len(og_have) / len(og_need), 4,
        f"{len(og_have)}/5: " + (", ".join(sorted(set(og_need) - set(og_have))) or "всё есть"),
        "Добавьте og:title, og:description, og:image (1200×630), og:url, og:type")
    add("twitter", "meta", "Twitter Card", 1 if m.get("twitter:card") else 0, 1,
        m.get("twitter:card", "нет"), '<meta name="twitter:card" content="summary_large_image">')
    add("viewport", "meta", "viewport + charset", (0.5 if m.get("viewport") else 0) + (0.5 if m.get("charset") or m.get("content-type") else 0), 1,
        "ok" if m.get("viewport") else "Нет viewport", '<meta name="viewport" content="width=device-width, initial-scale=1">')
    add("lang", "meta", '<html lang="…">', 2 if p.lang else 0, 2,
        p.lang or "Нет lang", 'Укажите язык: <html lang="es-MX">')
    fav = any("icon" in l.get("rel", "").lower() for l in p.links)
    add("favicon", "meta", "Favicon", 1 if fav else 0, 1, "есть" if fav else "нет",
        '<link rel="icon" href="/favicon.svg"> — favicon показывается в выдаче Google и ИИ-ответах')
    hreflang = [l for l in p.links if l.get("hreflang")]
    add("hreflang", "meta", "hreflang (мультиязычность)", 1 if hreflang else 0.5, 1,
        f"{len(hreflang)} альтернатив" if hreflang else "Нет hreflang (ок, если сайт на одном языке)",
        "Если есть версии на нескольких языках — добавьте <link rel=alternate hreflang=…>")

    # ── Structure (15) ──
    h1 = [h for lv, h in p.headings if lv == 1]
    add("h1", "structure", "Ровно один H1", 3 if len(h1) == 1 else (1.5 if h1 else 0), 3,
        f"{len(h1)} шт." + (f": «{h1[0][:70]}»" if h1 else ""), "Один H1 с главным смыслом страницы")
    levels = [lv for lv, _ in p.headings]
    skips = sum(1 for a, b in zip(levels, levels[1:]) if b > a + 1)
    add("hierarchy", "structure", "Иерархия заголовков без пропусков", 2 if skips == 0 and levels else 0, 2,
        f"Пропусков уровней: {skips}", "Не прыгайте с H2 на H4 — ИИ режет страницу на фрагменты по заголовкам")
    h2 = levels.count(2)
    add("h2", "structure", "≥3 подзаголовков H2", 2 if h2 >= 3 else h2 * 0.6, 2, f"H2: {h2}",
        "Разбейте контент на смысловые блоки H2")
    imgs = p.images
    no_alt = [i for i in imgs if not i.get("alt", "").strip()]
    alt_pts = 3 if not imgs else 3 * (1 - len(no_alt) / len(imgs))
    add("alt", "structure", "alt у изображений", alt_pts, 3,
        f"{len(imgs) - len(no_alt)}/{len(imgs)} с alt" if imgs else "Нет <img>", "Опишите каждое изображение в alt")
    words = len(re.findall(r"\w+", p.text))
    add("words", "structure", "Объём текста ≥ 300 слов", 3 if words >= 600 else (2 if words >= 300 else words / 150), 3,
        f"{words} слов", "Тонкий контент плохо ранжируется и редко цитируется")
    host = urllib.parse.urlparse(s.base_url).netloc
    internal = [a for a in p.anchors if a["href"] and not a["href"].startswith(("#", "mailto:", "tel:", "javascript:"))
                and (not urllib.parse.urlparse(a["href"]).netloc or urllib.parse.urlparse(a["href"]).netloc == host)]
    add("internal_links", "structure", "Внутренние ссылки на другие страницы", 2 if len(internal) >= 3 else len(internal) * 0.6, 2,
        f"{len(internal)} (якоря #… не считаются)",
        "Нужны отдельные страницы (о компании, услуги, FAQ, контакты) и ссылки на них")

    # ── Schema (20) ──
    add("jsonld", "schema", "Валидный JSON-LD", 4 if items and not ld_errors else (2 if items else 0), 4,
        (f"Типы: {', '.join(sorted(types))}" if items else "JSON-LD нет") + (f"; ошибок парсинга: {len(ld_errors)}" if ld_errors else ""),
        "Добавьте <script type=\"application/ld+json\"> — см. generate")
    org = next((i for i in items if schema_types([i]) & {"Organization", "Corporation", "LocalBusiness", "ProfessionalService"}), None)
    if org:
        rich = sum(1 for k in ("name", "url", "logo", "description", "sameAs", "contactPoint", "address") if org.get(k))
        add("org", "schema", "Organization (имя, лого, sameAs, контакты)", 5 * min(rich, 6) / 6, 5,
            f"{rich}/7 полей заполнено", "Дополните logo, sameAs (LinkedIn, Crunchbase, Wikidata), contactPoint, address")
    else:
        add("org", "schema", "Organization (имя, лого, sameAs, контакты)", 0, 5, "Нет Organization",
            "Organization — главный сигнал сущности для Google Knowledge Graph и LLM")
    add("website", "schema", "WebSite", 3 if "WebSite" in types else 0, 3, "есть" if "WebSite" in types else "нет",
        "Добавьте WebSite с name и url")
    add("faq_schema", "schema", "FAQPage", 4 if "FAQPage" in types else 0, 4, "есть" if "FAQPage" in types else "нет",
        "FAQ-разметка — один из самых цитируемых форматов в ИИ-ответах")
    extra = types & {"BreadcrumbList", "Article", "BlogPosting", "Service", "Product", "HowTo", "Offer", "Review"}
    add("schema_extra", "schema", "Доп. типы (Breadcrumb/Article/Service…)", 2 if extra else 0, 2,
        ", ".join(sorted(extra)) or "нет", "Опишите услуги через Service, статьи — через Article с dateModified")
    sameas = org.get("sameAs") if org else None
    n_same = len(sameas) if isinstance(sameas, list) else (1 if sameas else 0)
    add("sameas", "schema", "sameAs (связь с профилями бренда)", 2 if n_same >= 2 else n_same, 2,
        f"{n_same} ссылок", "Укажите LinkedIn, Crunchbase, X, Wikidata — так ИИ связывает бренд в одну сущность")

    # ── GEO (25) ──
    llms = s.llms
    # llms.txt weighs little since 2026: search AIs almost never fetch it (Ahrefs, May 2026: 97% of the files got no request;
    # Google's guide for generative AI features says such files are not needed). It stays as a cheap extra.
    add("llms", "geo", "/llms.txt (необязателен)", 1 if llms else 0, 1, "найден" if llms else "нет",
        "llms.txt поисковые ИИ почти не читают: дешёвое дополнение, не приоритет. Сгенерировать: generate")
    if llms:
        lines = [l for l in llms.splitlines() if l.strip()]
        ok_h1 = bool(lines and lines[0].startswith("# "))
        ok_bq = any(l.startswith(">") for l in lines)
        ok_links = len(re.findall(r"\[[^\]]+\]\([^)]+\)", llms))
        ok_sec = any(l.startswith("## ") for l in lines)
        sc = ok_h1 + ok_bq + (ok_links >= 3) + ok_sec
        add("llms_format", "geo", "Формат llms.txt (H1, >цитата, ## разделы, ссылки)", 1 * sc / 4, 1,
            f"H1:{'✓' if ok_h1 else '✗'} цитата:{'✓' if ok_bq else '✗'} разделы:{'✓' if ok_sec else '✗'} ссылок:{ok_links}",
            "Формат: # Имя → > краткое описание → ## Раздел → - [Страница](url): описание")
    else:
        add("llms_format", "geo", "Формат llms.txt", 0, 1, "нет файла", "")
    stats = len(STAT_RE.findall(p.text))
    add("statistics", "geo", "Конкретные цифры и факты", 3 if stats >= 5 else stats * 0.6, 3, f"{stats} числовых фактов",
        "Статистика и конкретика повышают цитируемость (исследование GEO, KDD 2024: до +40%)")
    ext = {urllib.parse.urlparse(a["href"]).netloc for a in p.anchors
           if a["href"].startswith("http") and urllib.parse.urlparse(a["href"]).netloc not in ("", host)}
    add("citations", "geo", "Ссылки на внешние источники", 3 if len(ext) >= 3 else len(ext), 3,
        f"{len(ext)} внешних доменов", "Ссылайтесь на первоисточники (регуляторы, исследования, СМИ)")
    q_heads = [h for _, h in p.headings if h.rstrip().endswith("?") or h.lstrip().startswith("¿")
                or (QUESTION_WORDS.match(h) and not h.rstrip().endswith((".", "!", "—")) and len(h) < 90 and " — " not in h)]
    qa = len(q_heads) + p.details
    add("qa_content", "geo", "Контент в формате вопрос–ответ", 3 if qa >= 3 else qa, 3,
        f"{len(q_heads)} вопросов-заголовков, {p.details} <details>",
        "Добавьте FAQ-блок: заголовки-вопросы так, как их задают ИИ-ассистенту")
    first_p = next((x for x in p.paragraphs if len(x) >= 40), "")
    fl = 40 <= len(first_p) <= 400
    add("front_loading", "geo", "Ответ в начале (front-loading)", 2 if fl else 0, 2,
        f"Первый абзац: {len(first_p)} симв." if first_p else "Нет вводного абзаца",
        "Сразу под H1 — 1–3 предложения: кто вы, что делаете, для кого")
    fresh = bool(p.time_values or m.get("article:modified_time") or any(i.get("dateModified") for i in items)
                 or s.headers.get("last-modified"))
    seen_date = bool(p.time_values or VISIBLE_DATE_RE.search(p.text))
    add("freshness", "geo", "Свежесть: дата в разметке и видимая дата проверки", 2 * fresh + 2 * seen_date, 4,
        f"в разметке: {'есть' if fresh else 'нет'}; на странице: {'есть' if seen_date else 'нет'}",
        "dateModified в JSON-LD + видимая строка «Actualizado / Revisado el …». По коммерческим запросам ИИ цитирует в основном "
        "страницы, обновлённые за последние полгода: меняйте дату только вместе с данными")
    named = any(isinstance(i.get(k), dict) and i[k].get("name") for i in items for k in ("author", "reviewedBy"))
    eeat = sum([
        bool(m.get("author") or named or BYLINE_RE.search(p.text)),
        any(ABOUT_RE.search(a["href"] + " " + a["text"]) and not a["href"].startswith("#") for a in p.anchors),
        bool(org and (org.get("address") or org.get("contactPoint"))),
    ])
    add("eeat", "geo", "E-E-A-T: автор или рецензент, «О нас», контакты", eeat, 3, f"{eeat}/3 сигналов",
        "Автор или рецензент с именем (реальный человек; выдуманный автор — цель спам-политик Google), «О нас», юр. адрес в разметке")
    discl = any(DISCLOSURE_RE.search(a["href"] + " " + a["text"]) and not a["href"].startswith("#") for a in p.anchors)
    add("disclosure", "geo", "Прозрачность: как сайт зарабатывает, методика", 3 if discl else 0, 3, "ссылка есть" if discl else "нет",
        "Страница «как мы зарабатываем / как работает сайт» и методика проверки данных, со ссылкой в подвале; "
        "на страницах с партнёрскими офферами — короткая строка о комиссии")
    add("lists_tables", "geo", "Списки и таблицы", 2 if (p.lists + p.tables) >= 2 else (p.lists + p.tables), 2,
        f"списков: {p.lists}, таблиц: {p.tables}", "ИИ охотно извлекает списки и таблицы сравнения")
    return out


# ─── Отчёт ────────────────────────────────────────────────────────────────────
def grade(score: float) -> str:
    return "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "F"


def summarize(checks: list[Check]) -> dict:
    cats = {}
    for c in CATS:
        cs = [x for x in checks if x.category == c]
        cats[c] = {"name": CATS[c], "points": round(sum(x.points for x in cs), 1), "max": sum(x.max for x in cs)}
    score = round(sum(x.points for x in checks), 1)
    fixes = sorted([x for x in checks if x.status != "pass" and x.fix], key=lambda x: x.points - x.max)
    return {"score": score, "grade": grade(score), "categories": cats, "fixes": fixes}


def render_text(s: Site, checks: list[Check], color: bool) -> str:
    C = (lambda code, t: f"\033[{code}m{t}\033[0m") if color else (lambda code, t: t)
    icon = {"pass": C("32", "✓"), "warn": C("33", "!"), "fail": C("31", "✗")}
    sm = summarize(checks)
    lines = [C("1", f"GEO/SEO аудит: {s.page_url or s.source}"),
             C("1", f"Итог: {sm['score']}/100  (оценка {sm['grade']})"), ""]
    for c, info in sm["categories"].items():
        lines.append(C("1;36", f"── {info['name']}  {info['points']}/{info['max']}"))
        for x in checks:
            if x.category == c:
                lines.append(f"  {icon[x.status]} {x.title:<46} {x.points:>4}/{x.max:<3} {x.message}")
        lines.append("")
    lines.append(C("1", "Что исправить в первую очередь:"))
    for i, x in enumerate(sm["fixes"][:12], 1):
        lines.append(f"  {i:>2}. [-{round(x.max - x.points, 1)}] {x.title}: {x.fix}")
    return "\n".join(lines)


def render_md(s: Site, checks: list[Check]) -> str:
    sm = summarize(checks)
    em = {"pass": "✅", "warn": "⚠️", "fail": "❌"}
    out = [f"# GEO/SEO аудит — {s.page_url or s.source}", "",
           f"**Итог: {sm['score']}/100 (оценка {sm['grade']})** · {dt.date.today().isoformat()}", "",
           "| Категория | Баллы |", "|---|---|"]
    out += [f"| {i['name']} | {i['points']}/{i['max']} |" for i in sm["categories"].values()]
    out += ["", "## Приоритетные исправления", ""]
    out += [f"{n}. **{x.title}** (−{round(x.max - x.points, 1)}): {x.fix}" for n, x in enumerate(sm["fixes"], 1)]
    for c, info in sm["categories"].items():
        out += ["", f"## {info['name']} — {info['points']}/{info['max']}", "", "| | Проверка | Баллы | Детали |", "|---|---|---|---|"]
        out += [f"| {em[x.status]} | {x.title} | {x.points}/{x.max} | {x.message.replace('|', '/')} |" for x in checks if x.category == c]
    return "\n".join(out) + "\n"


def cmd_audit(a):
    s = load_site(a.source, a.base_url or "")
    checks = run_checks(s)
    sm = summarize(checks)
    if a.format == "json":
        txt = json.dumps({"url": s.page_url or s.source, "score": sm["score"], "grade": sm["grade"],
                          "categories": sm["categories"], "checks": [dict(asdict(x), status=x.status) for x in checks]},
                         ensure_ascii=False, indent=2)
    elif a.format == "md":
        txt = render_md(s, checks)
    else:
        txt = render_text(s, checks, color=sys.stdout.isatty() and not a.out)
    if a.out:
        Path(a.out).write_text(txt, "utf-8")
        print(f"Отчёт сохранён: {a.out}  (итог {sm['score']}/100)")
    else:
        print(txt)
    if a.fail_under is not None and sm["score"] < a.fail_under:
        sys.exit(2)


# ─── Краулер ──────────────────────────────────────────────────────────────────
def crawl(start: str, max_pages: int = 50) -> list[dict]:
    pu = urllib.parse.urlparse(start)
    base = f"{pu.scheme}://{pu.netloc}"
    rp = urllib.robotparser.RobotFileParser()
    rb = fetch(base + "/robots.txt")
    rp.parse(rb.text.splitlines() if rb.ok else [])
    seen, queue, pages = set(), [start], []
    skip_ext = re.compile(r"\.(jpg|jpeg|png|gif|webp|svg|pdf|zip|mp4|mp3|css|js|ico|xml|txt|woff2?)$", re.I)
    while queue and len(pages) < max_pages:
        url = urllib.parse.urldefrag(queue.pop(0))[0]
        if url in seen or skip_ext.search(urllib.parse.urlparse(url).path) or not rp.can_fetch(USER_AGENT, url):
            continue
        seen.add(url)
        r = fetch(url)
        if not r.ok or "html" not in r.headers.get("content-type", "html"):
            continue
        p = parse_html(r.text)
        noindex = "noindex" in p.metas.get("robots", "").lower()
        canon = next((l.get("href") for l in p.links if "canonical" in l.get("rel", "").lower()), "")
        if not noindex:
            pages.append({"url": r.url, "title": re.sub(r"\s+", " ", p.title).strip(),
                          "description": p.metas.get("description", "").strip(),
                          "lastmod": _lastmod(r.headers.get("last-modified")), "canonical": canon,
                          "text": p.text[:20000]})
        for a_ in p.anchors:
            nu = urllib.parse.urljoin(r.url, a_["href"])
            if urllib.parse.urlparse(nu).netloc == pu.netloc and nu not in seen and "nofollow" not in a_["rel"]:
                queue.append(nu)
    return pages


def _lastmod(h: str | None) -> str:
    if not h:
        return ""
    try:
        return dt.datetime.strptime(h, "%a, %d %b %Y %H:%M:%S %Z").date().isoformat()
    except ValueError:
        return ""


def cmd_crawl(a):
    pages = crawl(a.url, a.max_pages)
    for pg in pages:
        pg.pop("text", None)
    txt = json.dumps(pages, ensure_ascii=False, indent=2)
    if a.out:
        Path(a.out).write_text(txt, "utf-8")
        print(f"Найдено страниц: {len(pages)} → {a.out}")
    else:
        print(txt)


# ─── Конфиг site.json ─────────────────────────────────────────────────────────
TEMPLATE = {
    "site_url": "https://example.com",
    "name": "Brand",
    "legal_name": "",
    "language": "es-MX",
    "alternate_languages": {},
    "title": "Brand — краткое ценностное предложение (30–65 символов)",
    "description": "Описание в 70–160 символов: кто вы, что делаете, для кого и где.",
    "summary": "Одно-два предложения для llms.txt: что это за компания и чем полезна.",
    "details": "Расширенное описание для LLM: услуги, рынки, отличия, факты и цифры.",
    "logo": "https://example.com/logo.png",
    "og_image": "https://example.com/og-image.png",
    "twitter": "",
    "same_as": ["https://www.linkedin.com/company/brand"],
    "email": "hello@example.com",
    "phone": "",
    "address": {"streetAddress": "", "addressLocality": "", "addressRegion": "", "postalCode": "", "addressCountry": "MX"},
    "area_served": ["MX"],
    "org_type": "Organization",
    "blog_path": "/blog/",
    "robots_policy": "open",
    "disallow": ["/admin/", "/api/", "/*?utm_"],
    "pages": [
        {"url": "/", "title": "Главная", "description": "", "section": "Main", "priority": 1.0, "changefreq": "weekly"}
    ],
    "faq": [
        {"q": "Вопрос так, как его задают ИИ-ассистенту?", "a": "Прямой ответ в 1–3 предложениях с конкретикой."}
    ],
    "services": [
        {"name": "Услуга", "description": "Описание услуги"}
    ],
}


def cmd_init(a):
    cfg = json.loads(json.dumps(TEMPLATE))
    if a.src:
        s = load_site(a.src, a.base_url or "")
        p = parse_html(s.html)
        items, _ = p.jsonld()
        m = p.metas
        if s.base_url:
            cfg["site_url"] = s.base_url
        cfg["title"] = re.sub(r"\s+", " ", p.title).strip() or cfg["title"]
        cfg["description"] = m.get("description") or m.get("og:description") or cfg["description"]
        cfg["summary"] = cfg["description"]
        cfg["details"] = next((x for x in p.paragraphs if len(x) > 60), cfg["details"])
        cfg["language"] = p.lang or cfg["language"]
        cfg["name"] = m.get("og:site_name") or re.split(r"\s[—|\-–:]\s", cfg["title"])[0]
        cfg["og_image"] = m.get("og:image", "")
        org = next((i for i in items if "Organization" in str(i.get("@type"))), {})
        cfg["same_as"] = org.get("sameAs", []) if isinstance(org.get("sameAs"), list) else []
        cfg["logo"] = org.get("logo", "") if isinstance(org.get("logo"), str) else ""
        cfg["faq"] = []
        cfg["services"] = []
        secs = [h for lv, h in p.headings if lv == 2]
        cfg["pages"] = [{"url": "/", "title": cfg["title"], "description": cfg["description"], "section": "Main",
                         "priority": 1.0, "changefreq": "weekly"}]
        cfg["_todo"] = ("Проверьте все поля. Заполните faq, services, same_as, logo, address. "
                        f"H2 на странице для идей: {secs[:10]}")
    out = Path(a.out)
    if out.exists() and not a.force:
        sys.exit(f"{out} уже существует (используйте --force)")
    out.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    print(f"Создан {out}. Заполните его и запустите: generate --config {out}")


def load_cfg(path: str) -> dict:
    cfg = json.loads(Path(path).read_text("utf-8"))
    cfg["site_url"] = cfg["site_url"].rstrip("/")
    return cfg


def absu(cfg: dict, u: str) -> str:
    return urllib.parse.urljoin(cfg["site_url"] + "/", u) if u else ""


# ─── Генераторы ───────────────────────────────────────────────────────────────
def gen_robots(cfg: dict) -> str:
    policy = cfg.get("robots_policy", "open")
    dis = cfg.get("disallow", [])
    L = [f"# robots.txt — {cfg['name']} — сгенерировано geo_seo.py {dt.date.today().isoformat()}",
         f"# Политика ИИ: {policy}", ""]

    def block(bots, allow: bool, comment: str):
        L.append(f"# {comment}")
        for b in bots:
            L.append(f"User-agent: {b}")
        if allow:
            L.append("Allow: /")
            L.extend(f"Disallow: {d}" for d in dis)
        else:
            L.append("Disallow: /")
        L.append("")

    search_user = list(AI_BOTS["search"]) + list(AI_BOTS["user"])
    if policy == "closed":
        block(list(AI_BOTS["training"]) + list(AI_BOTS["user"]) +
              [b for b in AI_BOTS["search"] if b not in ("Googlebot", "Bingbot", "Applebot")],
              False, "Все ИИ-боты заблокированы (классический поиск открыт)")
    else:
        block(search_user, True, "ИИ-поиск и запросы пользователей — разрешены (дают цитирования и трафик)")
        if policy == "search-only":
            block(list(AI_BOTS["training"]), False, "Боты обучения моделей — запрещены")
        else:
            block(list(AI_BOTS["training"]), True, "Боты обучения моделей — разрешены (присутствие бренда в знаниях LLM)")
    L.append("User-agent: *")
    L.append("Allow: /")
    L.extend(f"Disallow: {d}" for d in dis)
    L += ["", f"Sitemap: {cfg['site_url']}/sitemap.xml", ""]
    return "\n".join(L)


def gen_sitemap(cfg: dict, pages: list[dict]) -> str:
    today = dt.date.today().isoformat()
    alts = cfg.get("alternate_languages") or {}
    xh = ' xmlns:xhtml="http://www.w3.org/1999/xhtml"' if alts else ""
    L = ['<?xml version="1.0" encoding="UTF-8"?>', f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"{xh}>']
    for pg in pages:
        u = absu(cfg, pg["url"])
        L.append("  <url>")
        L.append(f"    <loc>{html.escape(u)}</loc>")
        L.append(f"    <lastmod>{pg.get('lastmod') or today}</lastmod>")
        if pg.get("changefreq"):
            L.append(f"    <changefreq>{pg['changefreq']}</changefreq>")
        if pg.get("priority") is not None:
            L.append(f"    <priority>{float(pg['priority']):.1f}</priority>")
        for lang, prefix in alts.items():
            path = urllib.parse.urlparse(u).path
            L.append(f'    <xhtml:link rel="alternate" hreflang="{lang}" href="{html.escape(absu(cfg, prefix.rstrip("/") + path))}"/>')
        L.append("  </url>")
    L.append("</urlset>")
    return "\n".join(L) + "\n"


def gen_llms(cfg: dict, pages: list[dict]) -> str:
    L = [f"# {cfg['name']}", "", f"> {cfg.get('summary') or cfg['description']}", ""]
    if cfg.get("details"):
        L += [cfg["details"], ""]
    facts = []
    if cfg.get("legal_name"):
        facts.append(f"- Legal entity: {cfg['legal_name']}")
    if cfg.get("area_served"):
        facts.append(f"- Area served: {', '.join(cfg['area_served'])}")
    if cfg.get("language"):
        facts.append(f"- Language: {cfg['language']}")
    if cfg.get("email"):
        facts.append(f"- Contact: {cfg['email']}")
    if facts:
        L += facts + [""]
    sections: dict[str, list[dict]] = {}
    for pg in pages:
        sections.setdefault(pg.get("section") or "Pages", []).append(pg)
    for sec, items in sections.items():
        if sec.lower() == "optional":
            continue
        L.append(f"## {sec}")
        L.append("")
        for pg in items:
            desc = f": {pg['description']}" if pg.get("description") else ""
            L.append(f"- [{pg.get('title') or pg['url']}]({absu(cfg, pg['url'])}){desc}")
        L.append("")
    if cfg.get("services"):
        L += ["## Services", ""] + [f"- **{x['name']}**: {x.get('description', '')}" for x in cfg["services"]] + [""]
    if cfg.get("faq"):
        L += ["## FAQ", ""]
        for f in cfg["faq"]:
            L += [f"### {f['q']}", "", f["a"], ""]
    opt = sections.get("Optional") or sections.get("optional")
    if opt or cfg.get("same_as"):
        L += ["## Optional", ""]
        L += [f"- [{pg.get('title') or pg['url']}]({absu(cfg, pg['url'])})" for pg in (opt or [])]
        L += [f"- [{urllib.parse.urlparse(u).netloc}]({u})" for u in cfg.get("same_as", [])]
        L.append("")
    return "\n".join(L)


def gen_llms_full(cfg: dict, crawled: list[dict]) -> str:
    L = [f"# {cfg['name']} — full text", "", f"> {cfg.get('summary') or cfg['description']}", ""]
    for pg in crawled:
        L += [f"## {pg.get('title') or pg['url']}", "", f"URL: {pg['url']}", "", pg.get("text", ""), ""]
    return "\n".join(L)


def gen_jsonld(cfg: dict) -> list[dict]:
    site = cfg["site_url"]
    org_id = site + "/#organization"
    org = {"@type": cfg.get("org_type") or "Organization", "@id": org_id, "name": cfg["name"], "url": site + "/"}
    if cfg.get("legal_name"):
        org["legalName"] = cfg["legal_name"]
    if cfg.get("description"):
        org["description"] = cfg["description"]
    if cfg.get("logo"):
        org["logo"] = {"@type": "ImageObject", "url": cfg["logo"]}
    if cfg.get("same_as"):
        org["sameAs"] = cfg["same_as"]
    if cfg.get("email") or cfg.get("phone"):
        cp = {"@type": "ContactPoint", "contactType": "customer support"}
        if cfg.get("email"):
            cp["email"] = cfg["email"]
        if cfg.get("phone"):
            cp["telephone"] = cfg["phone"]
        langs = [cfg.get("language")] + list((cfg.get("alternate_languages") or {}).keys())
        cp["availableLanguage"] = [l for l in dict.fromkeys(langs) if l]
        org["contactPoint"] = cp
    addr = {k: v for k, v in (cfg.get("address") or {}).items() if v}
    if len(addr) > 1:
        org["address"] = {"@type": "PostalAddress", **addr}
    if cfg.get("area_served"):
        org["areaServed"] = cfg["area_served"]
    graph = [org, {"@type": "WebSite", "@id": site + "/#website", "url": site + "/", "name": cfg["name"],
                   "inLanguage": cfg.get("language", ""), "publisher": {"@id": org_id}},
             {"@type": "WebPage", "@id": site + "/#webpage", "url": site + "/", "name": cfg.get("title", cfg["name"]),
              "description": cfg.get("description", ""), "isPartOf": {"@id": site + "/#website"},
              "about": {"@id": org_id}, "inLanguage": cfg.get("language", ""),
              "dateModified": dt.date.today().isoformat()}]
    for sv in cfg.get("services") or []:
        graph.append({"@type": "Service", "name": sv["name"], "description": sv.get("description", ""),
                      "provider": {"@id": org_id}, "areaServed": cfg.get("area_served", [])})
    if cfg.get("faq"):
        graph.append({"@type": "FAQPage", "@id": site + "/#faq", "mainEntity": [
            {"@type": "Question", "name": f["q"], "acceptedAnswer": {"@type": "Answer", "text": f["a"]}} for f in cfg["faq"]]})
    return graph


def jsonld_script(graph: list[dict]) -> str:
    body = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, indent=2)
    body = body.replace("</", "<\\/")  # защита от закрытия <script> внутри данных
    return '<script type="application/ld+json">\n' + body + "\n</script>"


def head_tags(cfg: dict, page_url: str = "/") -> list[tuple[str, str]]:
    """(ключ для дедупликации, html-тег)"""
    e = lambda x: html.escape(str(x), quote=True)  # noqa: E731
    url = absu(cfg, page_url)
    tags = [
        ("title", f"<title>{e(cfg['title'])}</title>"),
        ("description", f'<meta name="description" content="{e(cfg["description"])}">'),
        ("canonical", f'<link rel="canonical" href="{e(url)}">'),
        ("robots", '<meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1">'),
        ("og:type", '<meta property="og:type" content="website">'),
        ("og:site_name", f'<meta property="og:site_name" content="{e(cfg["name"])}">'),
        ("og:title", f'<meta property="og:title" content="{e(cfg["title"])}">'),
        ("og:description", f'<meta property="og:description" content="{e(cfg["description"])}">'),
        ("og:url", f'<meta property="og:url" content="{e(url)}">'),
        ("og:locale", f'<meta property="og:locale" content="{e(cfg.get("language", "en").replace("-", "_"))}">'),
        ("twitter:card", '<meta name="twitter:card" content="summary_large_image">'),
        ("twitter:title", f'<meta name="twitter:title" content="{e(cfg["title"])}">'),
        ("twitter:description", f'<meta name="twitter:description" content="{e(cfg["description"])}">'),
        ("llms", f'<link rel="alternate" type="text/markdown" title="llms.txt" href="{e(cfg["site_url"])}/llms.txt">'),
    ]
    if cfg.get("og_image"):
        tags += [("og:image", f'<meta property="og:image" content="{e(cfg["og_image"])}">'),
                 ("og:image:width", '<meta property="og:image:width" content="1200">'),
                 ("og:image:height", '<meta property="og:image:height" content="630">'),
                 ("twitter:image", f'<meta name="twitter:image" content="{e(cfg["og_image"])}">')]
    if cfg.get("twitter"):
        tags.append(("twitter:site", f'<meta name="twitter:site" content="{e(cfg["twitter"])}">'))
    alts = cfg.get("alternate_languages") or {}
    if alts:
        path = urllib.parse.urlparse(url).path
        for lang, prefix in alts.items():
            tags.append((f"hreflang:{lang}", f'<link rel="alternate" hreflang="{e(lang)}" href="{e(absu(cfg, prefix.rstrip("/") + path))}">'))
        tags.append(("hreflang:x-default", f'<link rel="alternate" hreflang="x-default" href="{e(url)}">'))
    return tags


def cmd_generate(a):
    cfg = load_cfg(a.config)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    pages = list(cfg.get("pages") or [{"url": "/", "title": cfg["name"]}])
    crawled = []
    if a.crawl:
        print(f"Обход {cfg['site_url']} (до {a.max_pages} страниц)…")
        crawled = crawl(cfg["site_url"] + "/", a.max_pages)
        known = {absu(cfg, p["url"]) for p in pages}
        for c in crawled:
            if c["url"] not in known and (not c["canonical"] or c["canonical"] == c["url"]):
                pages.append({"url": c["url"], "title": c["title"], "description": c["description"],
                              "section": "Pages", "lastmod": c["lastmod"]})
        print(f"  найдено {len(crawled)} страниц")
    files = {
        "robots.txt": gen_robots(cfg),
        "sitemap.xml": gen_sitemap(cfg, pages),
        "llms.txt": gen_llms(cfg, pages),
        "jsonld.html": jsonld_script(gen_jsonld(cfg)) + "\n",
        "head-snippet.html": "\n".join(t for _, t in head_tags(cfg)) + "\n" + jsonld_script(gen_jsonld(cfg)) + "\n",
    }
    if crawled:
        files["llms-full.txt"] = gen_llms_full(cfg, crawled)
    for name, content in files.items():
        (out / name).write_text(content, "utf-8")
        print(f"  ✓ {out / name}")
    ET.fromstring(files["sitemap.xml"].encode())  # самопроверка XML
    print("Готово. robots.txt, sitemap.xml, llms.txt* — в корень сайта; head-snippet.html — в <head>.")


def cmd_inject(a):
    cfg = load_cfg(a.config)
    src = Path(a.file)
    doc = src.read_text("utf-8")
    p = parse_html(doc)
    present = set(p.metas) | {"title"} if p.title.strip() else set(p.metas)
    for l in p.links:
        rel = l.get("rel", "").lower()
        if "canonical" in rel:
            present.add("canonical")
        if l.get("hreflang"):
            present.add(f"hreflang:{l['hreflang']}")
        if "llms" in l.get("href", ""):
            present.add("llms")
    added = [t for k, t in head_tags(cfg, a.page_url) if k not in present]
    have_types = schema_types(p.jsonld()[0])
    graph = [g for g in gen_jsonld(cfg) if g["@type"] not in have_types]
    if graph:
        added.append(jsonld_script(graph))
    if not p.lang:
        doc = re.sub(r"<html(\s|>)", f'<html lang="{cfg.get("language", "en")}"\\1', doc, count=1, flags=re.I)
    if added:
        block = "\n<!-- geo_seo.py: SEO/GEO -->\n" + "\n".join(added) + "\n<!-- /geo_seo.py -->\n"
        if re.search(r"</head>", doc, re.I):
            doc = re.sub(r"</head>", lambda _: block + "</head>", doc, count=1, flags=re.I)
        else:
            sys.exit("Не найден </head>")
    dst = Path(a.out) if a.out else src.with_name(src.stem + ".geo" + src.suffix)
    dst.write_text(doc, "utf-8")
    print(f"Добавлено элементов: {len(added)} → {dst}")
    print(f"JSON-LD типы добавлены: {', '.join(g['@type'] for g in graph) or 'нет (уже есть)'}")


# ─── Статьи: проверка черновика и сборка страницы ────────────────────────────
FAQ_HEAD_RE = re.compile(r"^(preguntas frecuentes|faq|frequently asked questions|часто задаваемые вопросы|вопросы и ответы)\b", re.I)
PLACEHOLDER_RE = re.compile(r"\[(fuente|source|источник|todo|tbd|dato|cifra)[^\]]*\]|\bTODO\b|\bXXX\b|https?://\.\.\.|Nombre Apellido|\|\s*…\s*\|", re.I)


def parse_frontmatter(text: str) -> tuple[dict, str]:
    meta: dict = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].strip().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip().strip('"').strip("'")
            text = text[end + 4:].lstrip("\n")
    return meta, text


def md_inline(s: str) -> str:
    s = html.escape(s, quote=False)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", s)

    def link(m):
        href = m.group(2).replace('"', "%22")
        ext = href.startswith("http")
        rel = ' rel="noopener"' if ext else ""
        return f'<a href="{href}"{rel}>{m.group(1)}</a>'
    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, s)


def md_to_html(md: str) -> str:
    """Небольшой рендер Markdown: заголовки, абзацы, списки, таблицы, цитаты, код."""
    out, lines, i = [], md.splitlines(), 0

    def slug(t):
        return re.sub(r"[^\w]+", "-", t.lower()).strip("-")[:60]
    while i < len(lines):
        ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        if ln.startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            out.append("<pre><code>" + html.escape("\n".join(lines[i + 1:j])) + "</code></pre>")
            i = j + 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)", ln)
        if m:
            lv, t = len(m.group(1)), m.group(2).strip()
            out.append(f'<h{lv} id="{slug(t)}">{md_inline(t)}</h{lv}>')
            i += 1
            continue
        if ln.lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            cells = lambda r: [c.strip() for c in r.strip().strip("|").split("|")]  # noqa: E731
            head = cells(ln)
            rows, j = [], i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                rows.append(cells(lines[j]))
                j += 1
            t = "<table><thead><tr>" + "".join(f"<th>{md_inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
            t += "".join("<tr>" + "".join(f"<td>{md_inline(c)}</td>" for c in r) + "</tr>" for r in rows)
            out.append(t + "</tbody></table>")
            i = j
            continue
        if re.match(r"^\s*([-*]|\d+\.)\s+", ln):
            ordered = bool(re.match(r"^\s*\d+\.", ln))
            items, j = [], i
            while j < len(lines) and re.match(r"^\s*([-*]|\d+\.)\s+", lines[j]):
                items.append(re.sub(r"^\s*([-*]|\d+\.)\s+", "", lines[j]))
                j += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{md_inline(x)}</li>" for x in items) + f"</{tag}>")
            i = j
            continue
        if ln.startswith(">"):
            buf, j = [], i
            while j < len(lines) and lines[j].startswith(">"):
                buf.append(lines[j].lstrip("> "))
                j += 1
            out.append("<blockquote><p>" + md_inline(" ".join(buf)) + "</p></blockquote>")
            i = j
            continue
        buf, j = [], i
        while j < len(lines) and lines[j].strip() and not re.match(r"^(#|```|>|\s*([-*]|\d+\.)\s|\s*\|)", lines[j]):
            buf.append(lines[j].strip())
            j += 1
        out.append("<p>" + md_inline(" ".join(buf)) + "</p>")
        i = j
    return "\n".join(out)


def md_sections(body: str) -> dict:
    """Структура черновика: H1, первый абзац, H2/H3, FAQ, ссылки, таблицы."""
    lines = body.splitlines()
    heads = [(len(m.group(1)), m.group(2).strip()) for m in (re.match(r"^(#{1,6})\s+(.*)", l) for l in lines) if m]
    paras, cur = [], []
    in_code = False
    for l in lines + [""]:
        if l.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if not l.strip() or re.match(r"^(#|>|\s*([-*]|\d+\.)\s|\s*\|)", l):
            if cur:
                paras.append(" ".join(cur))
                cur = []
        else:
            cur.append(l.strip())
    faq, in_faq, q, a = [], False, None, []
    for l in lines:
        m = re.match(r"^(#{2,3})\s+(.*)", l)
        if m and len(m.group(1)) == 2:
            if q:
                faq.append((q, " ".join(a).strip()))
                q, a = None, []
            in_faq = bool(FAQ_HEAD_RE.match(m.group(2).strip()))
            continue
        if in_faq and m and len(m.group(1)) == 3:
            if q:
                faq.append((q, " ".join(a).strip()))
            q, a = m.group(2).strip(), []
            continue
        if in_faq and q and l.strip():
            a.append(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", l.strip()))
    if q:
        faq.append((q, " ".join(a).strip()))
    links = re.findall(r"\[([^\]]+)\]\(([^)\s]+)\)", body)
    return {"heads": heads, "paras": paras, "faq": faq, "links": links,
            "tables": len(re.findall(r"^\s*\|?\s*:?-{3,}", body, re.M)),
            "lists": len(re.findall(r"(?:^|\n\n)\s*(?:[-*]|\d+\.)\s", body))}


def lint_article(meta: dict, body: str, site_url: str = "") -> list[Check]:
    sec = md_sections(body)
    plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", body)
    plain = re.sub(r"[#>*`|]", " ", plain)
    words = len(re.findall(r"\w+", plain))
    host = urllib.parse.urlparse(site_url).netloc
    out: list[Check] = []

    def add(id_, title, pts, mx, msg="", fix=""):
        out.append(Check(id_, "article", title, round(max(0, min(pts, mx)), 1), mx, msg, fix))

    t, d = meta.get("title", ""), meta.get("description", "")
    add("a_title", "title 30–65 символов", 6 if 30 <= len(t) <= 65 else (3 if t else 0), 6, f"{len(t)}: {t[:70]}",
        "В заголовке — запрос так, как его задают: «¿Cómo…?», «Qué es…», «Cuánto cuesta…»")
    add("a_desc", "description 70–160 символов", 5 if 70 <= len(d) <= 160 else (2 if d else 0), 5, f"{len(d)} симв.",
        "Краткий ответ на вопрос заголовка")
    add("a_meta", "slug, author, date", 4 * sum(bool(meta.get(k)) for k in ("slug", "author", "date")) / 3, 4,
        ", ".join(k for k in ("slug", "author", "date") if not meta.get(k)) or "всё есть",
        "Добавьте во frontmatter: slug, author (реальный человек), date (ГГГГ-ММ-ДД)")
    h1 = [h for lv, h in sec["heads"] if lv == 1]
    add("a_h1", "H1 отсутствует в теле (берётся из title) или он один", 3 if len(h1) <= 1 else 0, 3,
        f"H1 в тексте: {len(h1)}", "Оставьте максимум один # заголовок")
    vis = lambda x: re.sub(r"\*\*|`", "", re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", x))  # noqa: E731 — видимый текст
    first = vis(next((p for p in sec["paras"] if len(p) > 30), ""))
    add("a_answer_first", "Ответ в первом абзаце (40–320 симв.)", 10 if 40 <= len(first) <= 320 else (4 if first else 0), 10,
        f"{len(first)} симв.: «{first[:90]}…»" if first else "нет",
        "Первый абзац = прямой ответ на заголовок в 1–3 предложениях. ИИ цитирует именно его")
    h2 = [h for lv, h in sec["heads"] if lv == 2]
    add("a_h2", "≥4 раздела H2", 6 if len(h2) >= 4 else len(h2) * 1.5, 6, f"H2: {len(h2)}", "Разбейте на смысловые разделы")
    qh = [h for lv, h in sec["heads"] if lv in (2, 3) and (h.endswith("?") or h.startswith("¿"))]
    add("a_questions", "Заголовки-вопросы (≥3)", 8 if len(qh) >= 3 else len(qh) * 2.5, 8, f"{len(qh)} вопросов",
        "Формулируйте H2/H3 как вопросы клиентов")
    add("a_faq", "Блок FAQ (## Preguntas frecuentes + ### вопросы)", 8 if len(sec["faq"]) >= 3 else len(sec["faq"]) * 2.5, 8,
        f"{len(sec['faq'])} пар вопрос–ответ", "## Preguntas frecuentes, внутри ### ¿Вопрос? и ответ абзацем — уйдёт в FAQPage")
    nums = len(STAT_RE.findall(plain))
    add("a_numbers", "Конкретные цифры (≥6)", 8 if nums >= 6 else nums * 1.3, 8, f"{nums}",
        "Цифры, сроки, суммы, проценты — только реальные, со ссылкой на источник")
    ext = {urllib.parse.urlparse(u).netloc for _, u in sec["links"] if u.startswith("http") and urllib.parse.urlparse(u).netloc != host}
    add("a_sources", "Внешние источники (≥3 домена)", 8 if len(ext) >= 3 else len(ext) * 2.5, 8, ", ".join(sorted(ext)) or "нет",
        "Ссылайтесь на первоисточники: регуляторы (CNBV, Banxico, SAT), исследования, документацию")
    internal = [u for _, u in sec["links"] if u.startswith("/") or (host and urllib.parse.urlparse(u).netloc == host)]
    add("a_internal", "Внутренние ссылки (≥2)", 5 if len(internal) >= 2 else len(internal) * 2.5, 5, f"{len(internal)}",
        "Ссылки на страницы услуг, «Cómo funciona», контакты")
    add("a_struct", "Список или таблица", 5 if sec["tables"] or sec["lists"] >= 1 else 0, 5,
        f"таблиц: {sec['tables']}, списков: {sec['lists']}", "Сравнения — таблицей, шаги — нумерованным списком")
    add("a_length", "Объём 800–2500 слов", 8 if 800 <= words <= 2500 else (5 if 500 <= words < 800 or 2500 < words <= 3500 else 2), 8,
        f"{words} слов", "Глубина важна, но вода снижает цитируемость")
    unsourced = [p for p in sec["paras"] if STAT_RE.search(p) and "](" not in p]
    add("a_unsourced", "Цифры без ссылки в том же абзаце", 6 if not unsourced else max(0, 6 - 2 * len(unsourced)), 6,
        f"{len(unsourced)} абзацев: " + " | ".join(p[:60] for p in unsourced[:3]),
        "Каждой внешней цифре — ссылка. Свои данные помечайте: «según datos de Caudal (2026)»")
    ph = PLACEHOLDER_RE.findall(body)
    add("a_placeholders", "Нет заглушек [FUENTE]/TODO", 5 if not ph else 0, 5, f"{len(ph)} заглушек" if ph else "чисто",
        "Перед публикацией замените все [FUENTE], TODO, XXX")
    add("a_updated", "Дата обновления (updated)", 5 if meta.get("updated") or meta.get("date") else 0, 5,
        meta.get("updated") or meta.get("date") or "нет", "updated: ГГГГ-ММ-ДД → dateModified")
    return out


ARTICLE_CSS = """body{margin:0;font:17px/1.65 system-ui,-apple-system,Segoe UI,sans-serif;color:#1b1b1b;background:#fff}
main{max-width:720px;margin:0 auto;padding:32px 20px 64px}h1{font-size:clamp(28px,5vw,40px);line-height:1.15}
h2{margin-top:2em;line-height:1.2}h3{margin-top:1.5em}a{color:#0b5cad}table{border-collapse:collapse;width:100%;display:block;overflow-x:auto}
th,td{border:1px solid #ddd;padding:8px 10px;text-align:left}blockquote{margin:1em 0;padding:.5em 1em;border-left:4px solid #ddd;color:#444}
.meta{color:#666;font-size:14px}pre{background:#f5f5f5;padding:12px;overflow-x:auto}"""


def build_article(cfg: dict, meta: dict, body: str) -> tuple[str, dict, str]:
    """→ (html-страница, запись для sitemap, строка для llms.txt)"""
    e = lambda x: html.escape(str(x), quote=True)  # noqa: E731
    site = cfg["site_url"]
    base = cfg.get("blog_path", "/blog/").strip("/")
    slug_ = meta.get("slug") or re.sub(r"[^\w]+", "-", meta.get("title", "articulo").lower()).strip("-")
    ext = cfg.get("article_ext", "")
    path = f"/{base}/{slug_}{ext}" if base else f"/{slug_}{ext}"
    url = site + path
    lang = meta.get("lang") or cfg.get("language", "es")
    title, desc = meta.get("title", ""), meta.get("description", "")
    date, upd = meta.get("date", dt.date.today().isoformat()), meta.get("updated") or meta.get("date") or dt.date.today().isoformat()
    sec = md_sections(body)
    body_md = re.sub(r"^#\s+.*\n", "", body, count=1, flags=re.M)
    org_id = site + "/#organization"
    # a team byline ("Equipo editorial FinTienda") is the publishing organization, not a Person
    team = meta.get("author_type") == "Organization" or bool(re.match(r"(?i)equipo\b", meta.get("author", "")))
    author = ({"@id": org_id} if team else {"@type": "Person", "name": meta["author"]}) if meta.get("author") else {"@id": org_id}
    if meta.get("author_url") and meta.get("author") and not team:
        author["url"] = meta["author_url"]
    art = {"@type": "Article", "@id": url + "#article", "headline": title[:110], "description": desc,
           "inLanguage": lang, "datePublished": date, "dateModified": upd, "author": author,
           "publisher": {"@id": org_id}, "mainEntityOfPage": url, "isPartOf": {"@id": site + "/#website"}}
    if meta.get("image") or cfg.get("og_image"):
        art["image"] = meta.get("image") or cfg.get("og_image")
    if meta.get("keywords"):
        art["keywords"] = meta["keywords"]
    org = {"@type": cfg.get("org_type") or "Organization", "@id": org_id, "name": cfg["name"], "url": site + "/"}
    if cfg.get("logo"):
        org["logo"] = cfg["logo"]
    crumbs = {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": cfg["name"], "item": site + "/"},
        {"@type": "ListItem", "position": 2, "name": "Blog", "item": f"{site}/{base}/"},
        {"@type": "ListItem", "position": 3, "name": title, "item": url}]}
    graph = [art, org, crumbs]
    if sec["faq"]:
        graph.append({"@type": "FAQPage", "@id": url + "#faq", "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in sec["faq"] if a]})
    img = meta.get("image") or cfg.get("og_image", "")
    head = "\n".join(x for x in [
        f"<title>{e(title)}</title>",
        f'<meta name="description" content="{e(desc)}">',
        f'<link rel="canonical" href="{e(url)}">',
        '<meta name="robots" content="index, follow, max-image-preview:large, max-snippet:-1">',
        '<meta property="og:type" content="article">',
        f'<meta property="og:title" content="{e(title)}">',
        f'<meta property="og:description" content="{e(desc)}">',
        f'<meta property="og:url" content="{e(url)}">',
        f'<meta property="og:site_name" content="{e(cfg["name"])}">',
        f'<meta property="og:image" content="{e(img)}">' if img else "",
        f'<meta property="article:published_time" content="{e(date)}">',
        f'<meta property="article:modified_time" content="{e(upd)}">',
        f'<meta name="author" content="{e(meta["author"])}">' if meta.get("author") else "",
        '<meta name="twitter:card" content="summary_large_image">',
        jsonld_script(graph)] if x)
    by = f"{e(meta['author'])} · " if meta.get("author") else ""
    page = f"""<!DOCTYPE html>
<html lang="{e(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{head}
<style>{ARTICLE_CSS}</style>
</head>
<body>
<main>
<article>
<h1>{md_inline(title)}</h1>
<p class="meta">{by}<time datetime="{e(date)}">{e(date)}</time> · actualizado <time datetime="{e(upd)}">{e(upd)}</time></p>
{md_to_html(body_md)}
</article>
</main>
</body>
</html>
"""
    entry = {"url": path, "title": title, "description": desc, "section": "Blog", "lastmod": upd, "priority": 0.6}
    llms_line = f"- [{title}]({url}): {desc}"
    return page, entry, llms_line


# ─── Статья в оформлении сайта (--template) ──────────────────────────────────
GENERIC_ARTICLE_CSS = """.geo-article .geo-prose{max-width:720px}
.geo-article .geo-prose p{margin:0 0 1.05em}.geo-article .geo-prose ul,.geo-article .geo-prose ol{margin:0 0 1.2em}
.geo-article .geo-prose p.geo-meta{font-size:13px;line-height:1.5;margin-top:10px}
.geo-article .geo-prose blockquote{margin:1.2em 0;padding:.2em 0 .2em 1em;border-left:3px solid currentColor;opacity:.85}
.geo-article .geo-prose p,.geo-article .geo-prose li{font-size:17.5px;line-height:1.7}
.geo-article .geo-prose h2{margin:1.9em 0 .55em}.geo-article .geo-prose h3{margin:1.5em 0 .4em}
.geo-article .geo-prose ul,.geo-article .geo-prose ol{padding-left:1.25em;display:grid;gap:.45em}
.geo-article .geo-prose a{text-decoration:underline;text-underline-offset:3px}
.geo-article .geo-prose table{border-collapse:collapse;width:100%;margin:1.4em 0;font-size:15px;display:block;overflow-x:auto}
.geo-article .geo-prose th,.geo-article .geo-prose td{border:1px solid rgba(127,127,127,.3);padding:10px 12px;text-align:left;vertical-align:top}
.geo-article .geo-meta{font-size:14px;opacity:.75;margin-top:14px}
.geo-article .geo-crumbs{font-size:14px;opacity:.75}.geo-article .geo-crumbs a{color:inherit}
.geo-article .geo-faq details{border-bottom:1px solid rgba(127,127,127,.3);padding:14px 0}
.geo-article .geo-faq summary{cursor:pointer;font-weight:600}"""

URL_ATTR_RE = re.compile(r'(\s(?:href|src|action|poster|data-src)=)(["\'])(.*?)\2', re.I)


def absolutize(doc: str, base: str) -> str:
    """Относительные ссылки шаблона → абсолютные: страница статьи лежит глубже (/blog/…)."""
    def fix(m):
        u = m.group(3)
        if not u or u.startswith(("#", "http:", "https:", "//", "mailto:", "tel:", "data:", "javascript:")):
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}{urllib.parse.urljoin(base, u)}{m.group(2)}"
    doc = URL_ATTR_RE.sub(fix, doc)
    return re.sub(r"url\((['\"]?)(?!data:|https?:|//|#)([^)'\"]+)\1\)",
                  lambda m: f"url({m.group(1)}{urllib.parse.urljoin(base, m.group(2))}{m.group(1)})", doc)


def load_template(src: str) -> tuple[str, str]:
    if re.match(r"https?://", src, re.I):
        r = fetch(src)
        if not r.ok:
            sys.exit(f"Шаблон не загрузился: {src} ({r.error})")
        return r.text, r.url
    p = Path(src)
    return p.read_text("utf-8"), ""


def strip_seo_head(head: str) -> str:
    pats = [r"<title\b.*?</title>", r'<meta[^>]+name=["\']description["\'][^>]*>',
            r'<meta[^>]+name=["\']robots["\'][^>]*>', r'<meta[^>]+name=["\']author["\'][^>]*>',
            r'<meta[^>]+(?:property|name)=["\'](?:og|twitter|article):[^"\']*["\'][^>]*>',
            r'<link[^>]+rel=["\']canonical["\'][^>]*>', r'<link[^>]+hreflang=[^>]*>',
            r'<script[^>]+application/ld\+json[^>]*>.*?</script>']
    for p_ in pats:
        head = re.sub(p_, "", head, flags=re.I | re.S)
    return re.sub(r"\n\s*\n+", "\n", head)


def split_faq(body_md: str) -> tuple[str, list]:

    for m in re.finditer(r"^##\s+(.+)$", body_md, re.M):
        if FAQ_HEAD_RE.match(m.group(1).strip()):
            return body_md[:m.start()], md_sections(body_md[m.start():])["faq"]
    return body_md, []


MONTHS = {"es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
          "en": "January February March April May June July August September October November December",
          "ru": "января февраля марта апреля мая июня июля августа сентября октября ноября декабря"}


def human_date(iso: str, lang: str) -> str:
    try:
        d = dt.date.fromisoformat(iso[:10])
    except ValueError:
        return iso
    lg = (lang or "en")[:2]
    m = MONTHS.get(lg, MONTHS["en"]).split()[d.month - 1]
    return {"es": f"{d.day} de {m} de {d.year}", "ru": f"{d.day} {m} {d.year}"}.get(lg, f"{m} {d.day}, {d.year}")


# ─── Автоопределение оформления сайта ────────────────────────────────────────
SKIP_TEMPLATE_RE = re.compile(r"(privac|aviso|legal|terms|t[eé]rminos|cookie|login|signin|cart|checkout|"
                              r"\.(pdf|jpg|png|svg|zip|xml|txt)$)", re.I)


def pick_template(cfg: dict) -> str:
    """Выбрать внутреннюю страницу сайта как шаблон: шапка + футер + стили, но не главная."""
    site = cfg["site_url"]
    home = fetch(site + "/")
    if not home.ok:
        sys.exit(f"Сайт не открылся: {site} ({home.error}) — оформление взять неоткуда")
    host = urllib.parse.urlparse(home.url).netloc
    lang = (cfg.get("language") or "")[:2].lower()
    alt_prefixes = tuple("/" + v.strip("/") + "/" for v in (cfg.get("alternate_languages") or {}).values() if v.strip("/"))
    blog = "/" + cfg.get("blog_path", "/blog/").strip("/") + "/"
    seen, cands = set(), []
    for a in parse_html(home.text).anchors:
        u = urllib.parse.urldefrag(urllib.parse.urljoin(home.url, a["href"]))[0]
        pu = urllib.parse.urlparse(u)
        path = pu.path or "/"
        if pu.netloc != host or path in ("/", "") or u in seen or SKIP_TEMPLATE_RE.search(path):
            continue
        m = re.match(r"^/([a-z]{2})(/|$)", path)
        if (m and m.group(1) != lang) or path.startswith(alt_prefixes):
            continue  # другая языковая версия
        seen.add(u)
        score = (0 if path.startswith(blog) else 1, -path.count("/"))  # статья блога — лучший шаблон
        cands.append((score, u))
    for _, u in sorted(cands, reverse=True)[:6]:
        r = fetch(u)
        if r.ok and re.search(r"<main\b|</header>", r.text, re.I) and re.search(r"<footer\b", r.text, re.I):
            return u
    return home.url


def _classes(html_text: str, tag_re: str) -> list[str]:
    out = []
    for m in re.finditer(rf"<(?:{tag_re})\b[^>]*\bclass=[\"']([^\"']+)[\"']", html_text, re.I):
        out.extend(m.group(1).split())
    return out


def _most(items: list[str], pattern: str = "") -> str:
    from collections import Counter
    c = Counter(i for i in items if not pattern or re.search(pattern, i, re.I))
    return c.most_common(1)[0][0] if c else ""


def _hex_sat(v: str) -> tuple[float, float]:
    m = re.match(r"#([0-9a-f]{3}|[0-9a-f]{6})\b", v.strip(), re.I)
    if not m:
        return -1, -1
    h = m.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    mx, mn = max(r, g, b), min(r, g, b)
    lum = (mx + mn) / 2
    sat = 0 if mx == mn else (mx - mn) / (1 - abs(2 * lum - 1))
    return sat, lum


def detect_site_style(tpl: str) -> tuple[dict, str, dict]:
    """По HTML (с уже встроенным или скачанным CSS) находит классы компонентов сайта и
    CSS-переменные. Возвращает (article_markup, article_css, отчёт)."""
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", tpl, re.S | re.I))
    body = re.sub(r"<style.*?</style>|<script.*?</script>", "", tpl, flags=re.S | re.I)
    mk: dict = {}
    allc = _classes(body, r"div|section|span|p|main|article|header|footer|nav")
    mk["wrap"] = _most(allc, r"^(wrap|wrapper|container|inner|site-width|content-width|max-w-\w+|l-container)$")
    if not mk["wrap"]:
        sel = re.findall(r"\.([\w-]+)\s*\{[^}]*max-width:[^}]*margin:\s*0\s+auto", css)
        mk["wrap"] = sel[0] if sel else ""
    sec = _classes(body, "section")
    mk["section"] = _most(sec, r"^(pad|section|block|py-\d+|sec|space|band)$") or _most(sec)
    mk["eyebrow"] = _most(allc, r"^(eyebrow|kicker|overline|pretitle|tagline|label-top)$")
    mk["rule"] = _most(_classes(body, "div|hr"), r"^(rule|divider|separator|hr|line)$")
    # FAQ: класс контейнера вокруг <details> и класс ответа внутри
    dm = re.search(r"<(\w+)\b[^>]*class=[\"']([^\"']+)[\"'][^>]*>\s*<details", body, re.I)
    mk["faq"] = dm.group(2).split()[0] if dm else ""
    am = re.search(r"</summary>\s*<div\b[^>]*class=[\"']([^\"']+)[\"']", body, re.I)
    mk["faq_answer"] = am.group(1).split()[0] if am else ""
    # «шапка» внутренней страницы: класс первой секции внутри <main>
    mm = re.search(r"<main\b[^>]*>\s*(?:<!--.*?-->\s*)*<section\b[^>]*class=[\"']([^\"']+)[\"']", body, re.S | re.I)
    mk["hero"] = mm.group(1).split()[0] if mm and mm.group(1).split()[0] != mk["section"] else ""
    mk = {k: v for k, v in mk.items() if v}

    vars_ = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;}{]+)", css))
    pick = lambda pat: next((k for k in vars_ if re.search(pat, k, re.I)), "")  # noqa: E731
    colors = {k: _hex_sat(v) for k, v in vars_.items()}
    accent = pick(r"accent|primary|brand|link|main-color")
    if not accent:
        cand = sorted(((s, k) for k, (s, l_) in colors.items() if s > 0.35 and 0.2 < l_ < 0.6), reverse=True)
        accent = cand[0][1] if cand else ""
    # для текста ссылок берём более тёмный вариант акцента, если он есть (--x-deep / --x-dark)
    deep = next((k for k in vars_ if accent and k.startswith(accent) and re.search(r"deep|dark|strong|600|700", k)), "")
    soft = pick(r"soft|muted|secondary|subtle|gray|grey") if True else ""
    ink = pick(r"^--(ink|text|fg|foreground|body-color|color-text)$") or pick(r"ink|text-color|fg")
    line = pick(r"^--(line|border|rule|divider)") or pick(r"line|border")
    display = pick(r"display|heading|title-font|font-head")
    mono = pick(r"mono|code")
    v = lambda name, fb: f"var({name})" if name else fb  # noqa: E731
    link = v(deep or accent, "currentColor")
    css_out = f""".geo-article .geo-prose p,.geo-article .geo-prose li{{color:{v(soft, 'inherit')}}}
.geo-article .geo-prose strong,.geo-article .geo-prose h2,.geo-article .geo-prose h3{{color:{v(ink, 'inherit')}}}
.geo-article .geo-prose h2,.geo-article h2{{font-family:{v(display, 'inherit')};font-size:clamp(24px,2.8vw,32px);line-height:1.1;letter-spacing:-.015em}}
.geo-article .geo-prose a{{color:{link};text-decoration:none;border-bottom:1px solid {v(accent, 'currentColor')}}}
.geo-article .geo-prose li::marker{{color:{link};font-weight:600}}
.geo-article .geo-prose table{{border:1px solid {v(line, 'rgba(127,127,127,.3)')};border-radius:12px;border-collapse:separate;border-spacing:0;overflow:hidden}}
.geo-article .geo-prose th,.geo-article .geo-prose td{{border:0;border-bottom:1px solid {v(line, 'rgba(127,127,127,.3)')}}}
.geo-article .geo-prose tr:last-child td{{border-bottom:0}}
.geo-article .geo-prose th{{color:{link};font-family:{v(mono, 'inherit')};font-size:12px;letter-spacing:.08em;text-transform:uppercase}}
.geo-article .geo-crumbs,.geo-article .geo-meta{{font-family:{v(mono, 'inherit')};font-size:12.5px;color:{v(soft, 'inherit')};opacity:1}}
.geo-article .geo-crumbs{{margin-bottom:16px;text-transform:uppercase;letter-spacing:.06em;font-size:11.5px}}
.geo-article .geo-related{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px;margin-top:20px}}
.geo-article .geo-related a{{display:block;padding:18px;border:1px solid {v(line, 'rgba(127,127,127,.3)')};border-radius:14px;color:inherit;text-decoration:none}}
.geo-article .geo-related a:hover{{border-color:{v(accent, 'currentColor')}}}
.geo-article .geo-related small{{display:block;margin-top:6px;color:{v(soft, 'inherit')}}}"""
    report = {"markup": mk, "vars": {"accent": accent, "link": deep or accent, "soft": soft, "ink": ink,
                                     "line": line, "display": display, "mono": mono}}
    return mk, css_out, report


def resolve_site_style(cfg: dict, template_src: str = "") -> tuple[str, dict, str, dict]:
    """Шаблон и стиль: явные настройки из site.json важнее автоопределения."""
    tpl_url = template_src or cfg.get("article_template") or pick_template(cfg)
    tpl, real_url = load_template(tpl_url)
    tpl_abs = absolutize(tpl, real_url or tpl_url)
    mk, css, rep = detect_site_style(inline_css(tpl_abs))
    if "faq" not in mk:
        # на странице-шаблоне нет FAQ — берём оформление FAQ с главной того же сайта
        pu = urllib.parse.urlparse(real_url or tpl_url)
        home = fetch(f"{pu.scheme}://{pu.netloc}/") if pu.netloc else Resp("", error="no host")
        if home.ok:
            hm_, _, _ = detect_site_style(home.text)
            mk.update({k: v for k, v in hm_.items() if k in ("faq", "faq_answer")})
    mk.update(cfg.get("article_markup") or {})
    css = css + "\n" + (cfg.get("article_css") or "")
    rep["template"] = real_url or tpl_url
    return tpl_url, mk, css, rep


# ─── Ворота качества и дубли ─────────────────────────────────────────────────
STOP = set("de la el los las y o a en un una que por para con del al se es su sus lo como the of and to in for is are on what how".split())


def _tokens(s: str) -> set:
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return {w for w in s.split() if len(w) > 2 and w not in STOP}


def find_duplicate(meta: dict, articles_dir: Path, own_file: Path, against: list | None = None) -> tuple[str, float]:
    """Похожий по заголовку черновик (индекс Жаккара по словам заголовка).
    against — с какими файлами сравнивать (по умолчанию со всеми в папке)."""
    me = _tokens(meta.get("title", ""))
    best = ("", 0.0)
    for f in (against if against is not None else articles_dir.glob("*.md")):
        if f.resolve() == own_file.resolve():
            continue
        m, _ = parse_frontmatter(f.read_text("utf-8"))
        other = _tokens(m.get("title", ""))
        if me and other:
            j = len(me & other) / len(me | other)
            if j > best[1]:
                best = (m.get("title", f.name), j)
    return best


def related_articles(meta: dict, articles_dir: Path, own_file: Path, cfg: dict, n: int = 3) -> list[dict]:
    """Соседние статьи для перелинковки: общие слова в keywords/заголовке."""
    me = _tokens(meta.get("title", "") + " " + meta.get("keywords", ""))
    scored = []
    for f in articles_dir.glob("*.md"):
        if f.resolve() == own_file.resolve():
            continue
        m, b = parse_frontmatter(f.read_text("utf-8"))
        if PLACEHOLDER_RE.search(b) or not m.get("title"):
            continue
        other = _tokens(m.get("title", "") + " " + m.get("keywords", ""))
        scored.append((len(me & other), m))
    scored.sort(key=lambda x: -x[0])
    blog = "/" + cfg.get("blog_path", "/blog/").strip("/") + "/"
    return [{"title": m["title"], "description": m.get("description", ""),
             "url": blog + (m.get("slug") or re.sub(r"[^\w]+", "-", m["title"].lower()).strip("-")) + cfg.get("article_ext", "")}
            for _, m in scored[:n]]


def article_main(cfg: dict, meta: dict, body: str, url_path: str, mk: dict | None = None,
                 related: list | None = None) -> str:
    k = {"hero": "", "wrap": "", "eyebrow": "", "section": "", "rule": "", "faq": "", "faq_answer": "",
         "faq_title": "Preguntas frecuentes", "blog_label": "Blog", "related_title": "Artículos relacionados"}
    k.update(mk if mk is not None else (cfg.get("article_markup") or {}))
    e = lambda x: html.escape(str(x), quote=True)  # noqa: E731
    cls = lambda name, extra="": f' class="{e((k[name] + " " + extra).strip())}"' if (k[name] or extra) else ""  # noqa: E731
    body_md = re.sub(r"^#\s+.*\n", "", body, count=1, flags=re.M)
    prose_md, faq = split_faq(body_md)
    blog = "/" + cfg.get("blog_path", "/blog/").strip("/") + "/"
    date, upd = meta.get("date", ""), meta.get("updated") or meta.get("date", "")
    lang = meta.get("lang") or cfg.get("language", "en")
    by = f"{e(meta['author'])} · " if meta.get("author") else ""
    upd_word = {"es": "actualizado", "ru": "обновлено"}.get(lang[:2], "updated")
    upd_txt = f' · {upd_word} <time datetime="{e(upd)}">{e(human_date(upd, lang))}</time>' if upd and upd != date else ""
    out = ['<article class="geo-article">',
           f'<section{cls("hero")}><div{cls("wrap")}>',
           f'<nav class="geo-crumbs" aria-label="breadcrumb"><a href="/">{e(cfg["name"])}</a> / <a href="{e(blog)}">{e(k["blog_label"])}</a></nav>',
           f'<span{cls("eyebrow")}>{e(meta["eyebrow"])}</span>' if meta.get("eyebrow") else "",
           f'<h1>{md_inline(meta.get("h1") or meta.get("title", ""))}</h1>',
           f'<p class="geo-meta">{by}<time datetime="{e(date)}">{e(human_date(date, lang))}</time>{upd_txt}</p>',
           "</div></section>",
           f'<div{cls("rule")}></div>' if k["rule"] else "",
           f'<section{cls("section")}><div{cls("wrap")}><div class="geo-prose">',
           md_to_html(prose_md), "</div></div></section>"]
    if faq:
        items = "\n".join(
            f'<details{" open" if i == 0 else ""}><summary>{md_inline(q)}</summary>'
            f'<div{cls("faq_answer")}>{md_inline(a)}</div></details>' for i, (q, a) in enumerate(faq))
        out += [f'<section{cls("section")}><div{cls("wrap")}>',
                f'<h2>{e(k["faq_title"])}</h2>',
                f'<div{cls("faq", "geo-faq")}>{items}</div>', "</div></section>"]
    if related:
        cards = "".join(f'<a href="{e(r["url"])}"><strong>{e(r["title"])}</strong><small>{e(r["description"])}</small></a>'
                        for r in related)
        out += [f'<section{cls("section")}><div{cls("wrap")}>', f'<h2>{e(k["related_title"])}</h2>',
                f'<div class="geo-related">{cards}</div>',
                f'<p class="geo-meta" style="margin-top:18px"><a href="{e(blog)}">← {e(k["blog_label"])}</a></p>',
                "</div></section>"]
    out.append("</article>")
    return "\n".join(x for x in out if x)


def wrap_in_site(cfg: dict, style: dict, seo_head: str, main_html: str, lang: str) -> str:
    """Вставить готовый <main> в страницу сайта-шаблона, заменив SEO-теги в <head>."""
    tpl, real = load_template(style["template_url"])
    tpl = absolutize(tpl, real or style["template_url"])
    hm = re.search(r"<head[^>]*>(.*?)</head>", tpl, re.S | re.I)
    if not hm:
        sys.exit("В шаблоне нет <head>")
    css = GENERIC_ARTICLE_CSS + "\n" + style["css"]
    new_head = strip_seo_head(hm.group(1)).rstrip() + "\n" + seo_head + f"\n<style>{css}</style>\n"
    doc = tpl[:hm.start(1)] + new_head + tpl[hm.end(1):]
    if lang:
        doc = re.sub(r'(<html[^>]*\slang=)(["\'])[^"\']*\2', rf'\g<1>"{lang}"', doc, count=1, flags=re.I)
    mm = re.search(r"(<main\b[^>]*>)(.*)(</main>)", doc, re.S | re.I)
    if mm:
        doc = doc[:mm.start(2)] + "\n" + main_html + "\n" + doc[mm.end(2):]
    else:
        hd, ft = re.search(r"</header>", doc, re.I), re.search(r"<footer\b", doc, re.I)
        if not (hd and ft):
            sys.exit("В шаблоне нет <main> и пары </header>…<footer> — некуда вставить статью")
        doc = doc[:hd.end()] + f'\n<main>\n{main_html}\n</main>\n' + doc[ft.start():]
    alts = cfg.get("alternate_languages") or {}

    def relang(m):
        lg = m.group(2)
        return re.sub(r'href=(["\'])[^"\']*\1', f'href="{absu(cfg, alts.get(lg, f"/{lg}/"))}"', m.group(0), count=1)
    doc = re.sub(r'<a\b[^>]*\shreflang=(["\'])([\w-]+)\1[^>]*>', relang, doc)
    return re.sub(r'\saria-current=["\']page["\']', "", doc)


def get_style(cfg: dict, template_src: str = "", verbose: bool = True) -> dict:
    tpl_url, mk, css, rep = resolve_site_style(cfg, template_src)
    if verbose:
        print(f"  оформление: {rep['template']}")
        print(f"  классы сайта: {', '.join(f'{k}={v}' for k, v in mk.items()) or 'не найдены (общие стили)'}")
        vs = {k: v for k, v in rep["vars"].items() if v}
        print(f"  переменные: {', '.join(f'{k}={v}' for k, v in vs.items()) or 'нет'}")
    return {"template_url": rep["template"], "markup": mk, "css": css}


def build_article_templated(cfg: dict, meta: dict, body: str, style: dict, related: list | None = None,
                            noindex: bool = False) -> str:
    std_page, entry, _ = build_article(cfg, meta, body)
    seo_head = re.search(r'<meta name="viewport"[^>]*>\n(.*?)\n<style>', std_page, re.S).group(1)
    if noindex:
        seo_head = seo_head.replace('content="index, follow', 'content="noindex, follow', 1)
    main = article_main(cfg, meta, body, entry["url"], style["markup"], related)
    return wrap_in_site(cfg, style, seo_head, main, meta.get("lang") or cfg.get("language", ""))


def trim_words(text: str, limit: int) -> str:
    """Обрезать по границе слова; предпочтительно по концу предложения."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    dot = cut.rfind(". ")
    if dot > limit * 0.5:
        return cut[:dot + 1]
    return cut[:cut.rfind(" ")].rstrip(",;:—-") + "…"


def build_hub(cfg: dict, style: dict, articles: list[dict]) -> str:
    """Страница-список /blog/ в оформлении сайта, со схемой CollectionPage + ItemList."""
    e = lambda x: html.escape(str(x), quote=True)  # noqa: E731
    k = {"hero": "", "wrap": "", "eyebrow": "", "section": "", "rule": "", "blog_label": "Blog"}
    k.update(style["markup"])
    cls = lambda n: f' class="{e(k[n])}"' if k[n] else ""  # noqa: E731
    site, lang = cfg["site_url"], cfg.get("language", "es")
    blog = "/" + cfg.get("blog_path", "/blog/").strip("/") + "/"
    title = cfg.get("blog_title") or f"{k['blog_label']} — {cfg['name']}"
    lead = {"es": "Guías y respuestas de", "ru": "Статьи и ответы от", "pt": "Guias e respostas da"}.get(lang[:2], "Guides and answers from")
    desc = cfg.get("blog_description") or trim_words(f"{lead} {cfg['name']}. {cfg.get('description', '')}", 158)
    graph = [{"@type": "CollectionPage", "@id": site + blog, "url": site + blog, "name": title, "description": desc,
              "inLanguage": lang, "isPartOf": {"@id": site + "/#website"},
              "mainEntity": {"@type": "ItemList", "itemListElement": [
                  {"@type": "ListItem", "position": i + 1, "url": site + a["url"], "name": a["title"]}
                  for i, a in enumerate(articles)]}},
             {"@type": "BreadcrumbList", "itemListElement": [
                 {"@type": "ListItem", "position": 1, "name": cfg["name"], "item": site + "/"},
                 {"@type": "ListItem", "position": 2, "name": k["blog_label"], "item": site + blog}]}]
    seo_head = "\n".join([f"<title>{e(title)}</title>", f'<meta name="description" content="{e(desc)}">',
                          f'<link rel="canonical" href="{e(site + blog)}">',
                          '<meta name="robots" content="index, follow, max-image-preview:large">',
                          '<meta property="og:type" content="website">', f'<meta property="og:title" content="{e(title)}">',
                          f'<meta property="og:description" content="{e(desc)}">', f'<meta property="og:url" content="{e(site + blog)}">',
                          jsonld_script(graph)])
    cards = "".join(
        f'<a href="{e(a["url"])}"><strong>{e(a["title"])}</strong><small>{e(a["description"])}</small>'
        f'<small>{e(human_date(a.get("date", ""), lang))}</small></a>' for a in articles)
    main = "\n".join(x for x in [
        '<div class="geo-article">', f'<section{cls("hero")}><div{cls("wrap")}>',
        f'<nav class="geo-crumbs"><a href="/">{e(cfg["name"])}</a> / {e(k["blog_label"])}</nav>',
        f'<h1>{e(cfg.get("blog_h1") or k["blog_label"])}</h1>',
        f'<p class="geo-meta" style="max-width:60ch;font-family:inherit;font-size:17px">{e(desc)}</p>' if desc else "",
        "</div></section>", f'<div{cls("rule")}></div>' if k["rule"] else "",
        f'<section{cls("section")}><div{cls("wrap")}><div class="geo-related">{cards}</div></div></section>',
        "</div>"] if x)
    return wrap_in_site(cfg, style, seo_head, main, lang)


def inline_css(doc: str) -> str:
    """Для превью: встроить внешние CSS сайта (кроме Google Fonts) прямо в страницу."""
    def rep(m):
        tag = m.group(0)
        href = re.search(r'href=["\']([^"\']+)', tag)
        if not href or "fonts.googleapis.com" in href.group(1):
            return tag
        r = fetch(href.group(1))
        return f"<style>/* {href.group(1)} */\n{absolutize(r.text, href.group(1))}</style>" if r.ok else tag
    return re.sub(r'<link[^>]+rel=["\']stylesheet["\'][^>]*>', rep, doc, flags=re.I)


def _add_to_kit(kit: Path, cfg: dict, entries: list[tuple[dict, str]], remove_urls: list[str] = ()) -> None:
    """Добавить страницы в sitemap.xml/llms.txt набора и убрать оттуда страницы ниже порога."""
    sm, lt = kit / "sitemap.xml", kit / "llms.txt"
    if sm.is_file():
        xml = sm.read_text("utf-8")
        for u in remove_urls:
            xml = re.sub(rf"\s*<url>\s*<loc>{re.escape(html.escape(cfg['site_url'] + u))}</loc>.*?</url>", "", xml, flags=re.S)
        for entry, _ in entries:
            loc = f"<loc>{html.escape(cfg['site_url'] + entry['url'])}</loc>"
            if loc not in xml:
                xml = xml.replace("</urlset>", f"  <url>\n    {loc}\n    <lastmod>{entry['lastmod']}</lastmod>\n"
                                                f"    <priority>{entry['priority']:.1f}</priority>\n  </url>\n</urlset>")
        ET.fromstring(xml.encode())
        sm.write_text(xml, "utf-8")
    if lt.is_file():
        txt = lt.read_text("utf-8")
        for u in remove_urls:
            txt = re.sub(rf"^- \[[^\]]*\]\({re.escape(cfg['site_url'] + u)}\).*\n", "", txt, flags=re.M)
        for _, line in entries:
            if line in txt:
                continue
            if "\n## Blog\n" in txt:
                txt = txt.replace("\n## Blog\n\n", "\n## Blog\n\n" + line + "\n", 1)
            elif "\n## Optional" in txt:
                txt = txt.replace("\n## Optional", f"\n## Blog\n\n{line}\n\n## Optional", 1)
            else:
                txt = txt.rstrip() + f"\n\n## Blog\n\n{line}\n"
        lt.write_text(txt, "utf-8")


def _print_checks(title: str, checks: list[Check]) -> float:
    score = round(sum(c.points for c in checks), 1)
    color = sys.stdout.isatty()
    C = (lambda code, t: f"\033[{code}m{t}\033[0m") if color else (lambda code, t: t)
    icon = {"pass": C("32", "✓"), "warn": C("33", "!"), "fail": C("31", "✗")}
    print(C("1", f"Проверка статьи: {title}"))
    print(C("1", f"Итог: {score}/100 (оценка {grade(score)})"))
    for c in checks:
        print(f"  {icon[c.status]} {c.title:<48} {c.points:>4}/{c.max:<3} {c.message}")
    fixes = sorted([c for c in checks if c.status != "pass"], key=lambda c: c.points - c.max)
    if fixes:
        print(C("1", "\nЧто исправить:"))
        for i, c in enumerate(fixes, 1):
            print(f"  {i:>2}. [-{round(c.max - c.points, 1)}] {c.title}: {c.fix}")
    return score


def build_one(cfg: dict, md_file: Path, style: dict | None, out: Path, preview: bool, force: bool,
              verbose: bool = True, against: list | None = None) -> dict | None:
    """Проверить и собрать одну статью. Возвращает сведения для хаба или None."""
    meta, body = parse_frontmatter(md_file.read_text("utf-8"))
    checks = lint_article(meta, body, cfg.get("site_url", ""))
    score = _print_checks(meta.get("title") or md_file.name, checks) if verbose else round(sum(c.points for c in checks), 1)
    if PLACEHOLDER_RE.search(body) and not force:
        print(f"  ✗ {md_file.name}: в тексте заглушки — не собрана")
        return None
    min_score = float(cfg.get("article_min_score", 70))
    noindex = score < min_score
    dup, j = find_duplicate(meta, md_file.parent, md_file, against)
    if j >= 0.6 and not force:
        print(f"  ✗ {md_file.name}: почти дубль статьи «{dup}» (сходство заголовков {j:.0%}) — "
              "две страницы будут конкурировать. Объедините их или используйте --force")
        return None
    related = related_articles(meta, md_file.parent, md_file, cfg)
    std_page, entry, llms_line = build_article(cfg, meta, body)
    page = build_article_templated(cfg, meta, body, style, related, noindex) if style else std_page
    out.mkdir(parents=True, exist_ok=True)
    slug_ = entry["url"].rstrip("/").rsplit("/", 1)[-1]
    slug_ = slug_[:-5] if slug_.endswith(".html") else slug_
    (out / f"{slug_}.html").write_text(page, "utf-8")
    if preview:
        (out / f"{slug_}.preview.html").write_text(inline_css(page), "utf-8")
    state = f"noindex: оценка {score} < {min_score:g}, в sitemap/llms не попадёт" if noindex else f"оценка {score}"
    print(f"  ✓ {out / (slug_ + '.html')} → {cfg['site_url']}{entry['url']} ({state})")
    return {"title": meta.get("title", ""), "description": meta.get("description", ""), "url": entry["url"],
            "date": meta.get("date", ""), "entry": entry, "llms": llms_line, "noindex": noindex, "score": score}


def cmd_article(a):
    meta, body = parse_frontmatter(Path(a.file).read_text("utf-8"))
    cfg = load_cfg(a.config) if a.config and Path(a.config).is_file() else {}
    if a.check_only or not cfg:
        score = _print_checks(meta.get("title") or a.file, lint_article(meta, body, cfg.get("site_url", "")))
        if not cfg and not a.check_only:
            print("\nДля сборки страницы нужен --config site.json")
        sys.exit(2 if (a.fail_under and score < a.fail_under) else 0)
    print()
    style = None if a.plain else get_style(cfg, a.template or "")
    info = build_one(cfg, Path(a.file), style, Path(a.out), a.preview, a.force)
    if info and a.kit:
        _add_to_kit(Path(a.kit), cfg, [] if info["noindex"] else [(info["entry"], info["llms"])],
                    [info["url"]] if info["noindex"] else [])
        print(f"  ✓ набор обновлён: {a.kit}")


def cmd_blog(a):
    """Собрать все статьи из папки + страницу-список /blog/ в оформлении сайта."""
    cfg = load_cfg(a.config)
    src = Path(a.articles)
    files = sorted(src.glob("*.md"))
    if not files:
        sys.exit(f"В {src} нет черновиков .md")
    print(f"Сборка блога: {len(files)} черновиков")
    style = get_style(cfg, a.template or "")
    out = Path(a.out)
    # по дате: при почти-дубле остаётся более ранняя статья, поздняя отклоняется
    files.sort(key=lambda f: (parse_frontmatter(f.read_text("utf-8"))[0].get("date", ""), f.name))
    built, done = [], []
    for f in files:
        x = build_one(cfg, f, style, out, a.preview, a.force, verbose=False, against=list(done))
        if x:
            built.append(x)
            done.append(f)
    live = sorted([b for b in built if not b["noindex"]], key=lambda b: b["date"], reverse=True)
    hub = build_hub(cfg, style, live)
    (out / "index.html").write_text(hub, "utf-8")
    if a.preview:
        (out / "index.preview.html").write_text(inline_css(hub), "utf-8")
    blog = "/" + cfg.get("blog_path", "/blog/").strip("/") + "/"
    print(f"  ✓ {out / 'index.html'} → {cfg['site_url']}{blog} (статей в списке: {len(live)})")
    # сироты: статья без входящих ссылок, кроме хаба
    if a.kit:
        hub_entry = {"url": blog, "lastmod": dt.date.today().isoformat(), "priority": 0.7}
        hub_line = f"- [{cfg.get('blog_title') or 'Blog'}]({cfg['site_url']}{blog}): índice de artículos"
        _add_to_kit(Path(a.kit), cfg, [(hub_entry, hub_line)] + [(b["entry"], b["llms"]) for b in live],
                    [b["url"] for b in built if b["noindex"]])
        print(f"  ✓ набор обновлён: {a.kit}")
    print(f"\nЗагрузите папку {out} на сайт как {blog} и добавьте ссылку на {blog} в меню или футер.")



ARTICLE_TEMPLATE = """---
title: ¿Pregunta tal como la hace el cliente? (30–65 caracteres)
description: Respuesta corta en 70–160 caracteres.
slug: pregunta-del-cliente
author: Nombre Apellido
author_url: https://www.linkedin.com/in/...
date: {today}
updated: {today}
keywords: palabra clave 1, palabra clave 2
---

Respuesta directa en 1–3 frases: qué es, para quién, con un dato concreto y su [fuente](https://...).

## ¿Primera pregunta del cliente?

Texto con cifras reales y enlaces a fuentes. Enlace interno a [cómo funciona](/como-funciona.html).

## Comparación

| Criterio | Opción A | Opción B |
|---|---|---|
| Costo | … | … |

## ¿Segunda pregunta?

1. Paso uno
2. Paso dos

## Conclusión

Resumen y siguiente paso: [agenda una llamada](/#contacto).

## Preguntas frecuentes

### ¿Pregunta 1?

Respuesta en 1–3 frases.

### ¿Pregunta 2?

Respuesta en 1–3 frases.
"""


def cmd_article_new(a):
    p = Path(a.file)
    if p.exists() and not a.force:
        sys.exit(f"{p} уже существует (--force)")
    p.write_text(ARTICLE_TEMPLATE.format(today=dt.date.today().isoformat()), "utf-8")
    print(f"Создан шаблон статьи: {p}")


# ─── pSEO: массовые страницы из данных ───────────────────────────────────────
# Модель данных: одна строка = один продукт (карта). Поля — см. PSEO_FIELDS.
# Страницы: карточка эмитента, тип/сегмент, сравнение пары, хабы.
# Тексты пишет Claude/автор в брифах (.md); всё числовое — только из данных.
PSEO_FIELDS = ["emisor_razon_social", "emisor_slug", "emisor_nombre", "producto", "figura", "tipo", "segmentos",
               "cat_promedio_pct", "tasa_anual_pct", "anualidad_mxn", "ingreso_minimo_mxn", "edad_minima",
               "requiere_buro", "red", "beneficios", "url_producto", "fecha_verificacion", "afiliado"]
TEXT_SLOT_RE = re.compile(r"\[TEXTO[^\]]*\]")


def slugify(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def read_table(path: str) -> list[dict]:
    """CSV или XLSX (первый лист, строка заголовков = первая строка с 'emisor_slug' или 'producto')."""
    p = Path(path)
    if p.suffix.lower() == ".csv":
        import csv
        with p.open(encoding="utf-8-sig", newline="") as f:
            return [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]
    if p.suffix.lower() == ".xlsx":
        import zipfile
        z = zipfile.ZipFile(p)
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
        sheet = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))[0]
        rows = []
        for row in ET.fromstring(z.read(sheet)).iter(f"{{{ns['m']}}}row"):
            vals = {}
            for c in row.findall("m:c", ns):
                col = re.match(r"[A-Z]+", c.get("r")).group()
                v = c.find("m:v", ns)
                if c.get("t") == "s" and v is not None:
                    val = shared[int(v.text)]
                elif c.get("t") == "inlineStr":
                    val = "".join(t.text or "" for t in c.iter(f"{{{ns['m']}}}t"))
                else:
                    val = v.text if v is not None else ""
                vals[col] = (val or "").strip()
            rows.append(vals)
        hdr_i = next((i for i, r in enumerate(rows) if {"emisor_slug", "producto"} & set(r.values())), None)
        if hdr_i is None:
            sys.exit(f"{path}: не найдена строка заголовков с полями emisor_slug/producto")
        hdr = rows[hdr_i]
        return [{hdr[c]: r.get(c, "") for c in hdr} for r in rows[hdr_i + 1:] if any(r.values())]
    sys.exit("Данные: нужен .csv или .xlsx")


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("%", "").replace("$", "").strip())
    except ValueError:
        return None


def _fresh(d: str, days: int = 180) -> bool:
    try:
        return (dt.date.today() - dt.date.fromisoformat(d[:10])).days <= days
    except ValueError:
        return False


def normalize_products(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        if not (r.get("emisor_slug") or r.get("emisor_nombre") or r.get("emisor_razon_social")):
            continue
        p = dict(r)
        p["emisor_slug"] = slugify(r.get("emisor_slug") or r.get("emisor_nombre") or r.get("emisor_razon_social"))
        p["emisor_nombre"] = r.get("emisor_nombre") or r.get("producto") or r.get("emisor_razon_social")
        p["segmentos_l"] = [slugify(s) for s in re.split(r"[;,]", r.get("segmentos", "")) if s.strip()]
        p["tipo_slug"] = slugify(r.get("tipo", ""))
        for k in ("cat_promedio_pct", "tasa_anual_pct", "anualidad_mxn", "ingreso_minimo_mxn", "edad_minima"):
            p[k + "_n"] = _num(r.get(k, ""))
        out.append(p)
    return out


def pseo_quality(products: list[dict], kind: str) -> tuple[int, list[str]]:
    """0–100 по данным страницы. Логика как в pSEO Studio: без данных — тонкая страница."""
    n, flags, s = len(products), [], 0
    need = {"emisor": 1, "tipo": 3, "comparar": 2}.get(kind, 1)
    if n == 0:
        return 0, ["no_products"]
    s += 25 if n >= need else int(25 * n / need)
    if n < need:
        flags.append(f"products<{need}")
    share = lambda f: sum(1 for p in products if f(p)) / n  # noqa: E731
    for w, name, f in ((25, "cat", lambda p: p["cat_promedio_pct_n"] is not None),
                       (15, "anualidad", lambda p: p["anualidad_mxn_n"] is not None),
                       (10, "ingreso_minimo", lambda p: p["ingreso_minimo_mxn_n"] is not None),
                       (5, "requiere_buro", lambda p: p.get("requiere_buro", "") != ""),
                       (10, "fuente", lambda p: p.get("url_producto", "").startswith("http")),
                       (10, "verificado_180d", lambda p: _fresh(p.get("fecha_verificacion", "")))):
        sh = share(f)
        s += round(w * sh)
        if sh < 0.5:
            flags.append(f"sin_{name}")
    return min(s, 100), flags


def pseo_plan(cfg: dict, products: list[dict]) -> list[dict]:
    pc = cfg.get("pseo") or {}
    labels = pc.get("labels", {})
    pages = []
    by_em: dict = {}
    for p in products:
        by_em.setdefault(p["emisor_slug"], []).append(p)
    for slug, ps in sorted(by_em.items()):
        pages.append({"id": f"emisor:{slug}", "kind": "emisor", "slug": slug, "url": f"/emisores/{slug}/",
                      "name": ps[0]["emisor_nombre"], "products": ps})
    groups: dict = {}
    for p in products:
        for key in ([p["tipo_slug"]] if p["tipo_slug"] else []) + p["segmentos_l"]:
            groups.setdefault(key, []).append(p)
    for key, ps in sorted(groups.items()):
        pages.append({"id": f"tipo:{key}", "kind": "tipo", "slug": key, "url": f"/tarjetas/{key}/",
                      "name": labels.get(key, key.replace("-", " ").capitalize()), "products": ps})
    for a, b in pc.get("comparisons", []):
        a, b = sorted((slugify(a), slugify(b)))
        ps = by_em.get(a, [])[:1] + by_em.get(b, [])[:1]
        na = by_em.get(a, [{}])[0].get("emisor_nombre", a)
        nb = by_em.get(b, [{}])[0].get("emisor_nombre", b)
        pages.append({"id": f"comparar:{a}-vs-{b}", "kind": "comparar", "slug": f"{a}-vs-{b}",
                      "url": f"/comparar/{a}-vs-{b}/", "name": f"{na} vs {nb}", "products": ps, "pair": (a, b)})
    seen_ids = set()
    pages = [pg for pg in pages if not (pg["id"] in seen_ids or seen_ids.add(pg["id"]))]
    min_score = float(pc.get("min_score", 60))
    for pg in pages:
        pg["score"], pg["flags"] = pseo_quality(pg["products"], pg["kind"])
        need = {"tipo": int(pc.get("min_products_tipo", 3)), "comparar": 2}.get(pg["kind"], 1)
        # жёсткий минимум (как MIN_PRODUCTS в pSEO Studio): подборка из 1–2 карт — не сравнение
        pg["index"] = pg["score"] >= min_score and len(pg["products"]) >= need
        pg["canonical"] = pg["url"]
    # дубли: две подборки с одинаковым набором продуктов → вторая канонизируется на первую
    sets: dict = {}
    for pg in sorted([p for p in pages if p["kind"] == "tipo"], key=lambda p: (len(p["slug"]), p["slug"])):
        key = tuple(sorted(id(x) for x in pg["products"]))
        if key in sets:
            pg["canonical"], pg["index"] = sets[key]["url"], False
            pg["flags"].append(f"duplicate_of:{sets[key]['slug']}")
        else:
            sets[key] = pg
    # граф ссылок: эмитент ↔ его подборки, подборка → эмитенты, сравнение → оба эмитента
    idx = {pg["id"]: pg for pg in pages}
    for pg in pages:
        links = []
        if pg["kind"] == "emisor":
            keys = {k for p in pg["products"] for k in ([p["tipo_slug"]] if p["tipo_slug"] else []) + p["segmentos_l"]}
            links = [f"tipo:{k}" for k in sorted(keys)]
            links += [c["id"] for c in pages if c["kind"] == "comparar" and pg["slug"] in c["pair"]]
        elif pg["kind"] == "tipo":
            links = sorted({f"emisor:{p['emisor_slug']}" for p in pg["products"]})[:12]
        elif pg["kind"] == "comparar":
            links = [f"emisor:{s}" for s in pg["pair"]]
        pg["links"] = [i for i in links if i in idx and idx[i]["index"]][:12]
    return pages


def print_plan(pages: list[dict]) -> None:
    from collections import Counter
    print(f"{'Тип':<10}{'всего':>7}{'в индекс':>10}{'noindex':>9}")
    for kind in ("emisor", "tipo", "comparar"):
        ps = [p for p in pages if p["kind"] == kind]
        if ps:
            ok = sum(p["index"] for p in ps)
            print(f"{kind:<10}{len(ps):>7}{ok:>10}{len(ps) - ok:>9}")
    reasons = Counter(f for p in pages if not p["index"] for f in p["flags"] if not f.startswith("duplicate_of"))
    if reasons:
        print("\nПочему страницы тонкие (сколько страниц):")
        for r, c in reasons.most_common(8):
            print(f"  {r:<22} {c}")
    ready = sorted([p for p in pages if p["index"]], key=lambda p: -p["score"])
    if ready:
        print("\nЛучшие кандидаты:", ", ".join(f"{p['url']} ({p['score']})" for p in ready[:6]))


def _facts(pg: dict) -> str:
    """Факты для автора текста — из данных, со ссылками на источники."""
    lines = []
    for p in pg["products"][:15]:
        bits = [f"{k}={p.get(k)}" for k in ("producto", "figura", "tipo", "cat_promedio_pct", "anualidad_mxn",
                                           "ingreso_minimo_mxn", "requiere_buro", "red", "beneficios")
                if p.get(k)]
        src = p.get("url_producto", "")
        lines.append(f"- {p['emisor_nombre']}: " + "; ".join(bits) + (f" (fuente: {src}, {p.get('fecha_verificacion', '')})" if src else ""))
    return "\n".join(lines)


BRIEF_HINTS = {
    "emisor": ("{name}: requisitos, CAT y anualidad", "Qué es {name}, para quién es y cuáles son sus costos reales."),
    "tipo": ("Tarjetas {name_l}: comparativa", "Qué significa {name_l}, para quién conviene y cómo elegir."),
    "comparar": ("{name}: ¿cuál conviene?", "Diferencias clave entre {name} con datos verificados."),
}


def cmd_pseo(a):
    cfg = load_cfg(a.config)
    products = normalize_products(read_table(a.data))
    pages = pseo_plan(cfg, products)
    if a.action == "plan":
        print(f"Продуктов в данных: {len(products)}, эмитентов: {len({p['emisor_slug'] for p in products})}\n")
        print_plan(pages)
        if a.out:
            Path(a.out).write_text(json.dumps([{k: v for k, v in p.items() if k != "products"} | {"products": len(p["products"])}
                                                for p in pages], ensure_ascii=False, indent=2), "utf-8")
            print(f"\nПлан: {a.out}")
        return
    bdir = Path(a.dir)
    if a.action == "brief":
        bdir.mkdir(parents=True, exist_ok=True)
        made = 0
        for pg in pages:
            if not (pg["index"] or a.all):
                continue
            f = bdir / f"{pg['kind']}-{pg['slug']}.md"
            if f.exists():
                continue
            t, d = BRIEF_HINTS[pg["kind"]]
            nm = pg["name"]
            f.write_text(f"""---
page_id: {pg['id']}
title: [TEXTO: título 30–65 caracteres, idea: «{t.format(name=nm, name_l=nm.lower())}»]
description: [TEXTO: 70–160 caracteres, idea: «{d.format(name=nm, name_l=nm.lower())}»]
author: {cfg.get('pseo', {}).get('author', '')}
---

[TEXTO: respuesta directa en 1–3 frases, con el dato más útil de abajo]

## [TEXTO: pregunta clave del usuario sobre {nm}]

[TEXTO: 2–4 párrafos. Solo datos de la lista de abajo o de fuentes enlazadas. La tabla de comparación se agrega sola.]

## Preguntas frecuentes

### [TEXTO: pregunta 1]

[TEXTO: respuesta]

### [TEXTO: pregunta 2]

[TEXTO: respuesta]

### [TEXTO: pregunta 3]

[TEXTO: respuesta]

<!-- DATOS (no se publica): usa solo esto, no inventes cifras
{_facts(pg)}
-->
""", "utf-8")
            made += 1
        print(f"Брифов создано: {made} в {bdir} (существующие не тронуты). Заполните все [TEXTO …].")
        return
    if a.action == "build":
        style = None if a.plain else get_style(cfg, a.template or "")
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        ledger_f = out / "pseo_published.json"
        ledger = json.loads(ledger_f.read_text("utf-8")) if ledger_f.exists() else []
        ready, skipped = [], []
        for pg in pages:
            f = bdir / f"{pg['kind']}-{pg['slug']}.md"
            if not f.exists():
                skipped.append((pg["url"], "нет брифа"))
                continue
            meta, body = parse_frontmatter(f.read_text("utf-8"))
            body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
            if TEXT_SLOT_RE.search(body) or any(TEXT_SLOT_RE.search(meta.get(k, "")) for k in ("title", "description")):
                skipped.append((pg["url"], "незаполненные [TEXTO]"))
                continue
            ready.append((pg, meta, body))
        new = [r for r in ready if r[0]["url"] not in ledger]
        new.sort(key=lambda r: (-r[0]["index"], -r[0]["score"]))
        if a.limit:
            new = new[:a.limit]
        batch = [r for r in ready if r[0]["url"] in ledger] + new
        live_urls = {r[0]["url"] for r in batch if r[0]["index"]}
        by_id = {pg["id"]: pg for pg in pages}
        for pg, meta, body in batch:
            html_ = pseo_render(cfg, style, pg, meta, body, [by_id[i] for i in pg["links"] if by_id[i]["url"] in live_urls])
            dst = out / pg["url"].strip("/") / "index.html"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(html_, "utf-8")
            if a.preview:
                (dst.parent / "preview.html").write_text(inline_css(html_), "utf-8")
        live = [r for r in batch if r[0]["index"]]
        for kind, hub_url, title in (("emisor", "/emisores/", "Emisores de tarjetas de crédito"),
                                     ("tipo", "/tarjetas/", "Tarjetas de crédito por tipo"),
                                     ("comparar", "/comparar/", "Comparativas")):
            items = [{"title": m.get("title", pg["name"]), "description": m.get("description", ""), "url": pg["url"],
                      "date": ""} for pg, m, _ in live if pg["kind"] == kind]
            if items and style:
                hub = build_hub({**cfg, "blog_path": hub_url, "blog_title": title, "blog_h1": title,
                                 "blog_description": cfg.get("pseo", {}).get(f"hub_{kind}_description") or {
                                     "emisor": "Fichas de los emisores de tarjetas de crédito en México: CAT, anualidad y requisitos con fuente y fecha de verificación.",
                                     "tipo": "Tarjetas de crédito agrupadas por tipo y perfil, con comparativas de CAT, anualidad e ingreso mínimo.",
                                     "comparar": "Comparativas lado a lado entre tarjetas de crédito, con datos verificados de cada emisor."}[kind]},
                                {**style, "markup": {**style["markup"], "blog_label": title}}, items)
                (out / hub_url.strip("/")).mkdir(parents=True, exist_ok=True)
                (out / hub_url.strip("/") / "index.html").write_text(hub, "utf-8")
                if a.preview:
                    (out / hub_url.strip("/") / "preview.html").write_text(inline_css(hub), "utf-8")
        # sitemap-pseo.xml — только страницы в индексе
        today = dt.date.today().isoformat()
        urls = sorted({cfg["site_url"] + pg["url"] for pg, _, _ in live} |
                      {cfg["site_url"] + h for h, k in (("/emisores/", "emisor"), ("/tarjetas/", "tipo"), ("/comparar/", "comparar"))
                       if any(pg["kind"] == k for pg, _, _ in live)})
        sm = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
        sm += [f"  <url><loc>{html.escape(u)}</loc><lastmod>{today}</lastmod></url>" for u in urls]
        sm.append("</urlset>")
        (out / "sitemap-pseo.xml").write_text("\n".join(sm) + "\n", "utf-8")
        ET.fromstring("\n".join(sm).encode())
        ledger_f.write_text(json.dumps(sorted({r[0]["url"] for r in batch}), ensure_ascii=False, indent=1), "utf-8")
        if a.kit:
            kit = Path(a.kit)
            lt = kit / "llms.txt"
            if lt.is_file():
                txt = re.sub(r"\n## Emisores y tarjetas\n.*?(?=\n## |\Z)", "\n", lt.read_text("utf-8"), flags=re.S).rstrip()
                lines = [f"- [{m.get('title', pg['name'])}]({cfg['site_url']}{pg['url']}): {m.get('description', '')}" for pg, m, _ in live]
                lt.write_text(txt + "\n\n## Emisores y tarjetas\n\n" + "\n".join(lines) + "\n", "utf-8")
            robots = kit / "robots.txt"
            if robots.is_file() and "sitemap-pseo.xml" not in robots.read_text("utf-8"):
                robots.write_text(robots.read_text("utf-8").rstrip() + f"\nSitemap: {cfg['site_url']}/sitemap-pseo.xml\n", "utf-8")
        print(f"\nСобрано страниц: {len(batch)} (новых в этой порции: {len(new)}, в индексе: {len(live)}) → {out}")
        if skipped:
            from collections import Counter
            print("Не собраны:", ", ".join(f"{r} — {c}" for r, c in Counter(x[1] for x in skipped).items()))
        print(f"sitemap-pseo.xml: {len(urls)} адресов. Журнал выкладки: {ledger_f}")


def pseo_render(cfg: dict, style: dict | None, pg: dict, meta: dict, body: str, links: list[dict]) -> str:
    e = lambda x: html.escape(str(x), quote=True)  # noqa: E731
    site, lang = cfg["site_url"], cfg.get("language", "es")
    k = {"hero": "", "wrap": "", "eyebrow": "", "section": "", "rule": "", "faq": "", "faq_answer": ""}
    k.update((style or {}).get("markup", {}))
    cls = lambda n, extra="": f' class="{e((k[n] + " " + extra).strip())}"' if (k[n] or extra) else ""  # noqa: E731
    title, desc = meta.get("title", pg["name"]), meta.get("description", "")
    ps = pg["products"]
    upd = max((p.get("fecha_verificacion", "") for p in ps), default="") or dt.date.today().isoformat()
    hub = {"emisor": ("/emisores/", "Emisores"), "tipo": ("/tarjetas/", "Tarjetas"), "comparar": ("/comparar/", "Comparativas")}[pg["kind"]]
    money = lambda v: f"${v:,.0f}" if v is not None else "—"  # noqa: E731
    pct = lambda v: f"{v:.1f}%" if v is not None else "—"  # noqa: E731
    rows = "".join(
        f"<tr><td>{e(p.get('producto') or p['emisor_nombre'])}"
        + (f' <a href="{e(p["url_producto"])}" rel="{"sponsored noopener" if p.get("afiliado", "").lower().startswith("s") else "noopener"}">fuente</a>' if p.get("url_producto") else "")
        + f"</td><td>{pct(p['cat_promedio_pct_n'])}</td><td>{money(p['anualidad_mxn_n'])}</td>"
        f"<td>{money(p['ingreso_minimo_mxn_n'])}</td><td>{e(p.get('requiere_buro') or '—')}</td><td>{e(p.get('red') or '—')}</td></tr>"
        for p in sorted(ps, key=lambda p: (p["cat_promedio_pct_n"] is None, p["cat_promedio_pct_n"] or 0)))
    table = (f'<div class="geo-prose"><h2>Comparativa con datos verificados</h2><table><thead><tr><th>Tarjeta</th><th>CAT promedio</th>'
             f'<th>Anualidad</th><th>Ingreso mínimo</th><th>¿Pide buró?</th><th>Red</th></tr></thead><tbody>{rows}</tbody></table>'
             f'<p class="geo-meta">Datos verificados al {e(human_date(upd, lang))}. CAT sin IVA, solo para fines informativos.</p></div>')
    prose_md, faq = split_faq(re.sub(r"^#\s+.*\n", "", body, count=1, flags=re.M))
    parts = ['<div class="geo-article">', f'<section{cls("hero")}><div{cls("wrap")}>',
             f'<nav class="geo-crumbs"><a href="/">{e(cfg["name"])}</a> / <a href="{hub[0]}">{e(hub[1])}</a></nav>',
             f'<h1>{e(title)}</h1>',
             f'<p class="geo-meta">{e(meta["author"]) + " · " if meta.get("author") else ""}actualizado <time datetime="{e(upd)}">{e(human_date(upd, lang))}</time></p>',
             "</div></section>", f'<div{cls("rule")}></div>' if k["rule"] else "",
             f'<section{cls("section")}><div{cls("wrap")}><div class="geo-prose">{md_to_html(prose_md)}</div>{table}</div></section>']
    if faq:
        items = "".join(f'<details{" open" if i == 0 else ""}><summary>{md_inline(q)}</summary><div{cls("faq_answer")}>{md_inline(a_)}</div></details>'
                        for i, (q, a_) in enumerate(faq))
        parts.append(f'<section{cls("section")}><div{cls("wrap")}><h2>Preguntas frecuentes</h2><div{cls("faq", "geo-faq")}>{items}</div></div></section>')
    if links:
        cards = "".join(f'<a href="{e(l_["url"])}"><strong>{e(l_["name"])}</strong></a>' for l_ in links)
        parts.append(f'<section{cls("section")}><div{cls("wrap")}><h2>Relacionado</h2><div class="geo-related">{cards}</div></div></section>')
    parts.append("</div>")
    url = site + pg["url"]
    org_id = site + "/#organization"
    cards_ld = []
    for p in ps:
        c = {"@type": "CreditCard", "name": p.get("producto") or p["emisor_nombre"],
             "provider": {"@type": "Organization", "name": p.get("emisor_razon_social") or p["emisor_nombre"]}}
        if p["cat_promedio_pct_n"] is not None:
            c["annualPercentageRate"] = p["cat_promedio_pct_n"]
        if p["anualidad_mxn_n"] is not None:
            c["feesAndCommissionsSpecification"] = f"Anualidad {money(p['anualidad_mxn_n'])} MXN"
        if p.get("url_producto"):
            c["url"] = p["url_producto"]
        cards_ld.append(c)
    graph = [{"@type": "WebPage", "@id": url, "url": url, "name": title, "description": desc, "inLanguage": lang,
              "dateModified": upd, "isPartOf": {"@id": site + "/#website"}, "publisher": {"@id": org_id},
              "mainEntity": {"@type": "ItemList", "itemListElement": [
                  {"@type": "ListItem", "position": i + 1, "item": c} for i, c in enumerate(cards_ld)]}},
             {"@type": "BreadcrumbList", "itemListElement": [
                 {"@type": "ListItem", "position": 1, "name": cfg["name"], "item": site + "/"},
                 {"@type": "ListItem", "position": 2, "name": hub[1], "item": site + hub[0]},
                 {"@type": "ListItem", "position": 3, "name": title, "item": url}]}]
    if faq:
        graph.append({"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a_}}
                                                          for q, a_ in faq if a_]})
    robots_c = "index, follow, max-image-preview:large, max-snippet:-1" if pg["index"] else "noindex, follow"
    seo_head = "\n".join([f"<title>{e(title)}</title>", f'<meta name="description" content="{e(desc)}">',
                          f'<link rel="canonical" href="{e(site + pg["canonical"])}">', f'<meta name="robots" content="{robots_c}">',
                          '<meta property="og:type" content="website">', f'<meta property="og:title" content="{e(title)}">',
                          f'<meta property="og:description" content="{e(desc)}">', f'<meta property="og:url" content="{e(url)}">',
                          jsonld_script(graph)])
    main = "\n".join(x for x in parts if x)
    if style:
        return wrap_in_site(cfg, style, seo_head, main, lang)
    return f'<!DOCTYPE html><html lang="{e(lang)}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">{seo_head}<style>{ARTICLE_CSS}{GENERIC_ARTICLE_CSS}</style></head><body><main>{main}</main></body></html>'


# ─── CLI ──────────────────────────────────────────────────────────────────────
def main(argv=None):
    ap = argparse.ArgumentParser(prog="geo_seo.py", description="SEO + GEO аудит и настройка сайта",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("audit", help="аудит страницы (URL или локальный HTML)")
    s.add_argument("source")
    s.add_argument("--base-url", help="для локального файла: https://домен")
    s.add_argument("--format", choices=["text", "md", "json"], default="text")
    s.add_argument("--out")
    s.add_argument("--fail-under", type=float, help="код выхода 2, если оценка ниже порога (CI)")
    s.set_defaults(fn=cmd_audit)

    s = sub.add_parser("init", help="создать site.json")
    s.add_argument("--from", dest="src", help="URL или HTML для предзаполнения")
    s.add_argument("--base-url")
    s.add_argument("--out", default="site.json")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("generate", help="сгенерировать robots.txt, sitemap.xml, llms.txt, JSON-LD")
    s.add_argument("--config", default="site.json")
    s.add_argument("--out", default="geo_output")
    s.add_argument("--crawl", action="store_true", help="обойти сайт и добавить найденные страницы")
    s.add_argument("--max-pages", type=int, default=50)
    s.set_defaults(fn=cmd_generate)

    s = sub.add_parser("inject", help="дописать недостающие теги в HTML (в новый файл)")
    s.add_argument("file")
    s.add_argument("--config", default="site.json")
    s.add_argument("--page-url", default="/", help="путь этой страницы для canonical/og:url")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_inject)

    s = sub.add_parser("crawl", help="обойти сайт и вывести страницы (JSON)")
    s.add_argument("url")
    s.add_argument("--max-pages", type=int, default=50)
    s.add_argument("--out")
    s.set_defaults(fn=cmd_crawl)

    s = sub.add_parser("article", help="проверить черновик статьи (.md) и собрать HTML со схемой Article/FAQPage")
    s.add_argument("file")
    s.add_argument("--config", default="site.json")
    s.add_argument("--out", default="articles")
    s.add_argument("--kit", help="папка с sitemap.xml и llms.txt — добавить туда статью")
    s.add_argument("--check-only", action="store_true", help="только проверка, без сборки")
    s.add_argument("--fail-under", type=float)
    s.add_argument("--force", action="store_true", help="собрать даже с заглушками")
    s.add_argument("--template", help="URL/файл страницы-шаблона (по умолчанию скрипт сам выбирает внутреннюю страницу сайта)")
    s.add_argument("--plain", action="store_true", help="нейтральное оформление вместо оформления сайта")
    s.add_argument("--preview", action="store_true", help="ещё и копия со встроенным CSS для просмотра вне сайта")
    s.set_defaults(fn=cmd_article)

    s = sub.add_parser("blog", help="собрать все статьи из папки + страницу-список /blog/ в оформлении сайта")
    s.add_argument("--articles", default="articles", help="папка с черновиками .md")
    s.add_argument("--config", default="site.json")
    s.add_argument("--out", default="blog")
    s.add_argument("--kit", help="папка с sitemap.xml и llms.txt")
    s.add_argument("--template")
    s.add_argument("--preview", action="store_true")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_blog)

    s = sub.add_parser("pseo", help="массовые страницы из данных: plan → brief → build")
    s.add_argument("action", choices=["plan", "brief", "build"])
    s.add_argument("--data", required=True, help="CSV/XLSX: строка = продукт (поля в PSEO_FIELDS)")
    s.add_argument("--config", default="site.json")
    s.add_argument("--dir", default="briefs", help="папка брифов .md")
    s.add_argument("--out", help="plan: файл JSON; build: папка сайта")
    s.add_argument("--kit", help="папка с llms.txt и robots.txt")
    s.add_argument("--limit", type=int, help="build: сколько НОВЫХ страниц выложить в этой порции")
    s.add_argument("--all", action="store_true", help="brief: и для страниц ниже порога")
    s.add_argument("--template")
    s.add_argument("--plain", action="store_true")
    s.add_argument("--preview", action="store_true")
    s.set_defaults(fn=cmd_pseo)

    s = sub.add_parser("article-new", help="создать шаблон статьи .md")
    s.add_argument("file")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_article_new)

    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
