"""Сбор новостей из RSS-лент и чтение текста статей."""
from __future__ import annotations

import base64
import binascii
import calendar
import html
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import feedparser
import requests
import trafilatura
import yaml

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
ROOT = Path(__file__).resolve().parent.parent
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")


@dataclass
class Item:
    id: str
    source: str
    lang: str
    title: str
    summary: str
    link: str
    published: float  # unix time, UTC
    text: str = ""  # полный текст, если есть
    extra: dict = field(default_factory=dict)
    via: str = ""  # через какую ленту пришло (для Google News)


def clean(raw: str) -> str:
    return SPACE_RE.sub(" ", html.unescape(TAG_RE.sub(" ", raw or ""))).strip()


def _config() -> dict:
    return yaml.safe_load((ROOT / "feeds.yaml").read_text("utf-8"))


def load_feeds() -> list[dict]:
    return _config()["feeds"]


def no_link_domains() -> list[str]:
    return _config().get("no_link_domains", [])


def fetch_telegram(channel: str) -> tuple[list[dict], str]:
    """Публичный Telegram-канал через его веб-страницу t.me/s/<канал> (без ключей и входа)."""
    try:
        r = requests.get(f"https://t.me/s/{channel}", headers={"User-Agent": UA}, timeout=25)
    except requests.RequestException as e:
        return [], f"ошибка сети: {type(e).__name__}"
    if r.status_code != 200:
        return [], f"ответ {r.status_code}"
    entries = []
    for block in r.text.split('class="tgme_widget_message_wrap')[1:]:
        post = re.search(r'data-post="([^"]+)"', block)
        when = re.search(r'<time[^>]+datetime="([^"]+)"', block)
        body = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', block, re.S)
        if not (post and when and body):
            continue
        text = clean(body.group(1).replace("<br/>", " ").replace("<br>", " "))
        t = time.strptime(when.group(1)[:19], "%Y-%m-%dT%H:%M:%S")
        entries.append({
            "title": text[:140], "summary": text, "link": f"https://t.me/{post.group(1)}",
            "published_parsed": t, "content": [{"value": text}],
        })
    if not entries:
        return [], "200, но сообщений нет (канал закрыт или без веб-версии)"
    return entries, f"ok, {len(entries)} сообщений"


def fetch_feed(feed: dict) -> tuple[list[dict], str]:
    """Возвращает (записи, статус). Статус — для отчёта о лентах."""
    if feed.get("telegram"):
        return fetch_telegram(feed["telegram"])
    for attempt in range(3):  # Google News иногда отвечает 429 «слишком часто» — ждём и пробуем ещё раз
        try:
            r = requests.get(feed["url"], headers={"User-Agent": UA}, timeout=25)
        except requests.RequestException as e:
            return [], f"ошибка сети: {type(e).__name__}"
        if r.status_code != 429:
            break
        time.sleep(10 * (attempt + 1))
    if r.status_code != 200:
        return [], f"ответ {r.status_code}"
    parsed = feedparser.parse(r.content)
    if not parsed.entries:
        return [], "200, но записей нет"
    return parsed.entries, f"ok, {len(parsed.entries)} записей"


def _published(entry) -> float | None:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            return calendar.timegm(t)
    return None


CACHE = ROOT / "cache" / "items.jsonl"  # заметки, собранные днём (snapshot.py), чтобы утром видеть все сутки


def _records(feed: dict, entries: list) -> list[dict]:
    """Записи ленты в простом виде: их же сохраняет дневной сбор."""
    out = []
    for e in entries[:100]:
        pub = _published(e)
        link = e.get("link", "")
        title = clean(e.get("title", ""))
        if pub is None or not link or not title:
            continue
        source, home = feed["name"], ""
        if feed.get("aggregator"):
            # В Google News издание указано в <source>, а в конце заголовка « - Издание»
            src = (e.get("source") or {}).get("title") or ""
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            source = src or source
            home = (e.get("source") or {}).get("href") or ""
        text = ""
        if feed.get("full"):
            content = e.get("content") or []
            text = clean(content[0].get("value", "")) if content else ""
            if len(text) < 600:
                summ = clean(e.get("summary", ""))
                text = summ if len(summ) > 600 else ""
        out.append({
            "feed": feed["name"], "source": source, "lang": feed.get("lang", "el"), "title": title,
            "summary": clean(e.get("summary", ""))[:220], "link": link, "published": pub, "text": text[:5000],
            "via": feed["name"] if feed.get("aggregator") else "", "home": home, "signal": bool(feed.get("signal")),
            "competitor": bool(feed.get("competitor")),
        })
    return out


def load_cache() -> list[dict]:
    if not CACHE.exists():
        return []
    recs = []
    for line in CACHE.read_text("utf-8").splitlines():
        try:
            recs.append(json.loads(line))
        except ValueError:
            pass
    return recs


def fetch_all() -> tuple[list[dict], dict[str, str]]:
    recs, report = [], {}
    for feed in load_feeds():
        entries, status = fetch_feed(feed)
        report[feed["name"]] = status
        recs += _records(feed, entries)
    return recs, report


def collect(hours: float = 26) -> tuple[list[Item], dict[str, str]]:
    """Свежие записи из всех лент за последние `hours` часов: то, что в лентах сейчас,
    плюс собранное днём (иначе к утру вечерние заметки из лент уже выпадают)."""
    since = time.time() - hours * 3600
    live, report = fetch_all()
    cached = load_cache()
    if cached:
        report["(собрано днём)"] = f"{len(cached)} заметок в запасе"
    items: list[Item] = []
    seen_links: set[str] = set()
    seen_titles: set[str] = set()
    for r in live + cached:
        if r["published"] < since:
            continue
        link_key = r["link"].split("?")[0]
        key = r["title"].lower()[:80]
        if link_key in seen_links or key in seen_titles:
            continue
        seen_links.add(link_key)
        seen_titles.add(key)
        items.append(
            Item(
                id=f"n{len(items) + 1}", source=r["source"], lang=r["lang"], title=r["title"],
                summary=r["summary"], link=r["link"], published=r["published"], text=r["text"], via=r["via"],
                extra={**({"home": r["home"]} if r["home"] else {}), **({"signal": True} if r["signal"] else {}),
                       **({"competitor": True} if r.get("competitor") else {})},
            )
        )
    return items, report


# ---------- Отсев до отбора (бесплатно, без Claude) ----------
# За сутки набирается 3000–3500 заметок, и на таком списке Haiku иногда сдаётся (7 и 11.12).
# Здесь убираем то, что «Агора» всё равно не берёт, и повторы одной заметки из разных лент.
OFFTOPIC_URL = re.compile(
    r"/(sports?|spor|athlitika|athlitismos|podosfairo|mpasket|lifestyle|gossip|celebrities|showbiz|"
    r"zodia|horoscope|astrology|recipes|auto|moto|gaming)(/|$|-)", re.I)
OFFTOPIC_TITLE = re.compile(
    r"super ?league|champions league|europa league|conference league|euroleague|premier league|bundesliga|"
    r"serie a\b|la liga|ligue 1|\bnba\b|formula 1|\bf1\b|ποδοσφ|μπάσκετ|βόλεϊ|ζώδια|ωροσκόπ|"
    r"galatasaray|fenerbah|beşiktaş|süper lig|\bmaç\b|футбол|баскетбол|гороскоп", re.I)
STOP_WORDS_LEN = 4


def _title_key(title: str) -> frozenset[str]:
    """Заголовок без ударений, регистра и окончаний: «Μητσοτάκης στη Ρώμη» = «Μητσοτακης στη ρωμη!»."""
    t = "".join(c for c in unicodedata.normalize("NFD", title.lower()) if not unicodedata.combining(c))
    return frozenset(w[:6] for w in re.findall(r"\w+", t) if len(w) >= STOP_WORDS_LEN or w.isdigit())


def prefilter(items: list[Item]) -> tuple[list[Item], dict[str, int]]:
    """Убирает спорт и светское, а также повторы одной заметки (тот же заголовок в другой ленте).
    Номера заметок пересчитываются заново (n1, n2, …). Возвращает (заметки, сколько убрано и почему)."""
    out, seen, dropped = [], set(), {"спорт и светское": 0, "повторы": 0}
    for it in items:
        if OFFTOPIC_URL.search(it.link) or OFFTOPIC_TITLE.search(it.title):
            dropped["спорт и светское"] += 1
            continue
        key = _title_key(it.title)
        if len(key) >= 3 and key in seen:
            dropped["повторы"] += 1
            continue
        seen.add(key)
        out.append(it)
    for n, it in enumerate(out, 1):
        it.id = f"n{n}"
    return out, dropped


# ---------- Google News: настоящая ссылка вместо переадресации ----------
# В лентах Google News ссылка ведёт не на статью, а на news.google.com/rss/articles/<код>.
# Сама страница статьи по ней не открывается, поэтому раньше бот видел только заголовок и анонс.
# Код раскрываем так же, как это делает сам сайт Google News: берём подпись со страницы
# переадресации и спрашиваем у Google настоящий адрес. Это бесплатно (без Claude).
GN_RE = re.compile(r"^https?://news\.google\.com/(?:rss/)?(?:articles|read)/([A-Za-z0-9_-]+)")
GN_BATCH = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
_gn = {"fails": 0}  # после 3 неудач подряд (Google ограничил) больше не пытаемся в этом запуске


def _gn_old_format(code: str) -> str:
    """Старые коды Google News (до 2024 г.) содержат адрес прямо внутри."""
    try:
        raw = base64.urlsafe_b64decode(code + "=" * (-len(code) % 4))
    except (ValueError, binascii.Error):
        return ""
    m = re.search(rb"https?://[\x21-\x7e]+", raw)
    if not m or b"news.google" in m.group(0):
        return ""
    return m.group(0).decode("ascii", "ignore")


def resolve_google_news(link: str, session=requests) -> str:
    """Настоящий адрес статьи из ссылки Google News; пустая строка, если не вышло."""
    m = GN_RE.match(link or "")
    if not m or _gn["fails"] >= 3:
        return ""
    code = m.group(1)
    url = _gn_old_format(code)
    if url:
        return url
    try:
        page = session.get(f"https://news.google.com/rss/articles/{code}", headers={"User-Agent": UA}, timeout=15)
        sig = re.search(r'data-n-a-sg="([^"]+)"', page.text)
        ts = re.search(r'data-n-a-ts="([^"]+)"', page.text)
        if page.status_code != 200 or not (sig and ts):
            raise ValueError(f"страница переадресации: ответ {page.status_code}")
        req = ["garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1, None, None, None, None,
                               None, 0, 1], "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
               code, int(ts.group(1)), sig.group(1)]
        body = {"f.req": json.dumps([[["Fbv4je", json.dumps(req), None, "generic"]]])}
        r = session.post(GN_BATCH, data=body, timeout=15, headers={
            "User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
        url = _gn_parse(r.text) if r.status_code == 200 else ""
        if not url:
            raise ValueError(f"ответ Google {r.status_code}")
    except (requests.RequestException, ValueError) as e:
        _gn["fails"] += 1
        print(f"[feeds] Google News: ссылка не раскрыта ({e})")
        return ""
    _gn["fails"] = 0
    return url


def _gn_parse(text: str) -> str:
    """Достаёт адрес из ответа Google: ...[["wrb.fr","Fbv4je","[\"garturlres\",\"https://...\",1]",...]]"""
    for chunk in text.split("\n"):
        if "garturlres" not in chunk:
            continue
        try:
            outer = json.loads(chunk)
            inner = json.loads(outer[0][2])
        except (ValueError, IndexError, TypeError):
            continue
        if len(inner) > 1 and isinstance(inner[1], str) and inner[1].startswith("http"):
            return inner[1]
    return ""


# Иностранные издания называем со страной («пишет турецкая Sabah»): автору сводки подсказываем страну.
COUNTRY = {
    "Турция": ["dailysabah.com", "sabah.com.tr", "hurriyet", "trthaber.com", "trtworld.com", "ntv.com.tr",
               "sozcu.com.tr", "cumhuriyet.com.tr", "cnnturk.com", "duvarenglish.com", "turkishminute.com",
               "aa.com.tr", "milliyet.com.tr", "yenisafak.com", "haberturk.com"],
    "США": ["apnews.com", "bloomberg.com", "nytimes.com", "wsj.com", "washingtonpost.com", "cnn.com",
            "politico.com"],
    "Великобритания": ["reuters.com", "ft.com", "bbc.co.uk", "bbc.com", "theguardian.com", "economist.com"],
    "ЕС (Брюссель)": ["politico.eu", "euractiv.com", "euobserver.com"],
    "Германия": [".de/", "dw.com"],
    "Франция": [".fr/", "france24.com", "rfi.fr"],
    "Италия": [".it/", "ilsole24ore.com"],
}
COUNTRY_BY_LANG = {"tr": "Турция", "de": "Германия", "fr": "Франция", "it": "Италия"}


def country_of(item: Item) -> str:
    """Страна иностранного издания (для пометки «пишет турецкая Sabah»); для греческих и кипрских — пусто."""
    where = " ".join([item.link, item.extra.get("home", "")]).lower()
    for country, marks in COUNTRY.items():
        if any(mk in where + "/" for mk in marks):
            return country
    return COUNTRY_BY_LANG.get(item.lang, "") if item.via else ""


def read_article(item: Item, max_chars: int = 5000) -> str:
    """Текст статьи: из ленты, если он там полный, иначе со страницы.
    Для Google News сначала узнаём настоящий адрес и подставляем его в ссылку (её же увидят читатели)."""
    if len(item.text) >= 600:
        return item.text[:max_chars]
    if GN_RE.match(item.link):
        real = resolve_google_news(item.link)
        if not real:
            return item.summary
        item.link = real
    try:
        r = requests.get(item.link, headers={"User-Agent": UA}, timeout=25)
        if r.status_code == 200:
            text = trafilatura.extract(r.text, include_comments=False, include_tables=False) or ""
            if len(text) > 300:
                return SPACE_RE.sub(" ", text)[:max_chars]
    except requests.RequestException:
        pass
    return item.summary  # не удалось открыть — хотя бы анонс
