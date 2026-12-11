"""Ежедневная сводка «Агоры».

Запуск: python -m bot.daily
Переменные окружения:
  ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN — секреты (в GitHub: Settings → Secrets).
  PUBLISH=yes    — отправить в канал; иначе только черновик в out/ и archive/.
  POST_AT=07:30  — не публиковать раньше этого времени по Афинам.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import alert, costs, daily_pdf, feeds, llm, names, prompts, telegram

ROOT = Path(__file__).resolve().parent.parent
ARCHIVE = ROOT / "archive"
POST_TIME = "07:30"  # выход сводки по Афинам, 8:30 по Москве (Лена, 25.11.2026: между 7 и 8 утра по Афинам)
OUT = ROOT / "out"
ATHENS = ZoneInfo("Europe/Athens")
MOSCOW = ZoneInfo("Europe/Moscow")

MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
WEEKDAYS = "понедельник вторник среда четверг пятница суббота воскресенье".split()
BRIEF_ORDER = [
    "Политика", "Турция, Кипр и соседи", "Европа и мир", "Миграция", "Безопасность и море",
    "Экономика", "Общество", "Россия и Греция, русские в Греции",
]
WMO = {  # коды погоды Open-Meteo
    0: "ясно", 1: "в основном ясно", 2: "переменная облачность", 3: "облачно", 45: "туман", 48: "туман",
    51: "морось", 53: "морось", 55: "морось", 61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
    80: "ливни", 81: "ливни", 82: "сильные ливни", 95: "гроза", 96: "гроза с градом", 99: "гроза с градом",
    71: "снег", 73: "снег", 75: "сильный снег",
}


def ru_date(d: dt.date) -> str:
    return f"{WEEKDAYS[d.weekday()].capitalize()}, {d.day} {MONTHS[d.month - 1]} {d.year}"


def weather() -> str:
    """Погода в Афинах (Open-Meteo, бесплатно, без ключа)."""
    try:
        r = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": 37.98, "longitude": 23.73, "timezone": "Europe/Athens", "forecast_days": 2,
                "current": "temperature_2m,weather_code",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
            },
            timeout=20,
        ).json()
        cur, d = r["current"], r["daily"]
        rain = d["precipitation_probability_max"][0] or 0
        rain_txt = "дождь маловероятен" if rain < 30 else "возможен дождь" if rain < 60 else "ожидается дождь"
        return (
            f"Афины сегодня: {WMO.get(d['weather_code'][0], 'без осадков')}, сейчас {round(cur['temperature_2m']):+d}, "
            f"днём до {round(d['temperature_2m_max'][0]):+d}, {rain_txt} ({rain}%). "
            f"Завтра до {round(d['temperature_2m_max'][1]):+d}."
        )
    except Exception as e:  # погода не должна ломать сводку
        print(f"[daily] погода недоступна: {e}")
        return ""


def previous(today: dt.date) -> dict:
    for back in range(1, 4):
        f = ARCHIVE / f"{today - dt.timedelta(days=back)}.json"
        if f.exists():
            return json.loads(f.read_text("utf-8"))
    return {}


def recent(today: dt.date, days: int = 2) -> list[dict]:
    """Сводки за последние `days` дней (для проверки повторов)."""
    out = []
    for back in range(1, days + 1):
        f = ARCHIVE / f"{today - dt.timedelta(days=back)}.json"
        if f.exists():
            out.append(json.loads(f.read_text("utf-8")))
    return out


REPEAT_SIM = 0.6  # доля общих слов, с которой сюжет считается тем же, что был в прошлых сводках


def _words(text: str) -> set[str]:
    """Значимые слова без окончаний (первые 5 букв), чтобы «Тасуласа» и «Тасулас» совпадали."""
    return {w[:5] for w in re.findall(r"[а-яёa-zα-ωά-ώ0-9]+", text.lower()) if len(w) > 3}


def similarity(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / min(len(wa), len(wb))


def past_topics(days: list[dict]) -> list[str]:
    """Названия сюжетов и заголовки «Главного» из прошлых сводок."""
    out = []
    for data in days:
        out += [b["title"] for b in data.get("stories", [])]
        out += [m["headline"] for m in (data.get("digest") or {}).get("main", [])]
    return out


def seen_before(title: str, topics: list[str]) -> str:
    """Самый похожий прошлый сюжет, если он тот же; иначе пустая строка."""
    best = max(topics, key=lambda t: similarity(title, t), default="")
    return best if best and similarity(title, best) >= REPEAT_SIM else ""


def repeated_main(digest: dict, days: list[dict]) -> list[str]:
    """Заголовки «Главного», похожие на «Главное» прошлых сводок."""
    old = [m["headline"] for data in days for m in (data.get("digest") or {}).get("main", [])]
    return [m["headline"] for m in digest.get("main", []) if seen_before(m["headline"], old)]


def headlines_of(data: dict) -> list[str]:
    d = data.get("digest") or {}
    out = [m["headline"] for m in d.get("main", [])]
    for sec in d.get("brief", []):
        out += [f"{b['label']}: {b['text'][:80]}" for b in sec["bullets"] if b["label"]]
    out += [f"{b['label']}: {b['text'][:80]}" for b in d.get("mood", [])]
    return out


POSTS = Path(__file__).resolve().parent.parent / "posts"


def extra_posts(today: dt.date, days: int = 2) -> list[str]:
    """Сюжеты ручных дополнений («Ещё о главном») за прошлые дни: posts/ДАТА-*.html.
    Бот их не писал, но читатели их уже видели, поэтому повторять их как новость нельзя."""
    out = []
    for back in range(1, days + 1):
        day = today - dt.timedelta(days=back)
        for f in sorted(POSTS.glob(f"{day}-*.html")):
            for line in f.read_text("utf-8").splitlines():
                text = html.unescape(re.sub(r"<[^>]+>", "", line)).strip(" •")
                if len(text) > 12 and not text.isupper() and not text.startswith("Источники"):
                    out.append(text[:160])
    return out


# Новости без греческой стороны не берём (правило «Агоры»). Код проверяет это сам в рубриках,
# где такие сюжеты проскакивали (Эстония, Испания, Мавритания, авария в Ливии — 1–2.12).
GREEK_RUBRICS = {"eu_world", "neighbors", "migration", "security", "russia"}
GREEK_MARKERS = (
    "грец", "грек", "греч", "эллин", "афин", "кипр", "киприот", "мицотак", "эгейск", "крит", "пире", "салоник",
    "родос", "лесбос", "гавдос", "дендиас", "герапетрит", "плеврис", "тасулас", "кикилиас", "фанар", "варфолом",
    # Турция — главный сосед: её армия, F-35 и С-400 всегда касаются Греции
    "турц", "турецк", "анкар", "эрдоган", "фидан",
    "ελλάδ", "ελλαδ", "ελλην", "greece", "greek", "athens", "cyprus", "yunan",
)


def greek_side(title: str, facts: list[str]) -> bool:
    text = (title + " " + " ".join(facts)).lower()
    return any(m in text for m in GREEK_MARKERS)


FRESH_HOURS = 22  # заметка свежая, если вышла не раньше, чем за столько часов до сборки


def build(today: dt.date) -> dict:
    items, report = feeds.collect()
    by_id = {i.id: i for i in items}
    print(f"[daily] лент: {len(report)}, свежих заметок: {len(items)}")
    for name, status in report.items():
        print(f"   {name}: {status}")
    if len(items) < 15:
        raise SystemExit("Слишком мало свежих заметок — похоже, ленты не открываются. Сводка не собрана.")

    prev = previous(today)
    past = recent(today)
    extra = extra_posts(today)
    topics = past_topics(past) + [h for d in past for h in headlines_of(d)] + extra
    yest_txt = "\n".join(f"- {t}" for t in headlines_of(prev) + extra) or "(нет)"
    prev_watch = "\n".join(f"- {w}" for w in (prev.get("digest") or {}).get("watch", [])) or "(нет)"

    # 1. Haiku отбирает сюжеты по заголовкам
    listing = "\n".join(
        f"{i.id} | {'[сигнал] ' if i.extra.get('signal') else ''}{i.source} | {i.title} | {i.summary[:150]}" for i in items
    )
    sel = llm.ask(
        llm.HAIKU, prompts.SELECT_SYSTEM,
        f"Сюжеты вчерашней сводки:\n{yest_txt}\n\nЗаметки за сутки:\n{listing}",
        llm.Selection, effort="medium",
    )
    if not sel or not sel.stories:
        raise SystemExit("Отбор сюжетов не удался.")
    stories = sorted(sel.stories, key=lambda s: -s.importance)[:18]

    # 2. Haiku читает статьи по каждому сюжету
    blocks = []
    for n, st in enumerate(stories, 1):
        chosen, seen = [], set()
        for iid in st.item_ids:
            it = by_id.get(iid)
            # Telegram-каналы — только сигнал: факты и ссылки берём из изданий
            if it and not it.extra.get("signal") and it.source not in seen:
                chosen.append(it)
                seen.add(it.source)
            if len(chosen) == 3:
                break
        if not chosen:  # сюжет есть только в Telegram-канале — не подтверждён, не берём
            print(f"[daily] без подтверждения изданием, пропущен: {st.working_title}")
            continue
        texts = "\n\n".join(f"=== {it.id} | {it.source} | {it.title}\n{feeds.read_article(it)}" for it in chosen)
        # Словарь имён: только строки для тех, кто упомянут в этих статьях (дёшево и точно)
        name_hints = names.hints(texts)
        notes = llm.ask(
            llm.HAIKU, prompts.NOTES_SYSTEM,
            f"Вчерашняя сводка:\n{yest_txt}\n\nСюжет: {st.working_title}\n\n{texts}"
            + (f"\n\n{names.hints_block(name_hints)}" if name_hints else ""),
            llm.Notes, effort="low",
        )
        if not notes:
            continue
        # Повторы проверяет код, а не только модель: сюжет из прошлых сводок без нового — не берём,
        # с новым — берём как продолжение, но с пониженной важностью, чтобы не попал в «Главное».
        before = seen_before(st.working_title, topics)
        if before and not notes.is_new:
            print(f"[daily] повтор без нового, пропущен: {st.working_title} (было: {before})")
            continue
        # Модель иногда считает старое новым. Если сюжет уже был, а все статьи старше суток — это повтор.
        fresh_after = time.time() - FRESH_HOURS * 3600
        if before and not any(it.published >= fresh_after for it in chosen):
            print(f"[daily] повтор, свежих статей нет, пропущен: {st.working_title} (было: {before})")
            continue
        if st.rubric in GREEK_RUBRICS and not greek_side(st.working_title, notes.facts):
            print(f"[daily] без греческой стороны, пропущен: {st.working_title}")
            continue
        if not notes.is_new and st.importance < 4:
            continue
        blocks.append({
            "n": n, "title": st.working_title, "rubric": st.rubric,
            "importance": min(st.importance, 3) if before else st.importance, "seen_before": before,
            "facts": notes.facts, "disagreement": notes.disagreement, "dates_ahead": notes.dates_ahead,
            "names": name_hints,
            "sources": [
                {"id": it.id, "name": it.source, "url": it.link, "title": it.title, "home": it.extra.get("home", ""),
                 "country": feeds.country_of(it)}
                for it in chosen
            ],
        })

    # 3. Sonnet пишет сводку
    material = "\n\n".join(
        f"Сюжет {b['n']}: {b['title']} [рубрика {b['rubric']}, важность {b['importance']}]\n"
        + (f"ПРОДОЛЖЕНИЕ: в прошлых сводках уже было «{b['seen_before']}». Пиши только новое за сутки; "
           "в «Главное» — только если сегодня случилось новое крупное событие (решение, голосование, арест, жертвы).\n"
           if b.get("seen_before") else "")
        + "\n".join(f"- {f}" for f in b["facts"])
        + (f"\nРасхождения: {b['disagreement']}" if b["disagreement"] else "")
        + (f"\nДаты впереди: {'; '.join(b['dates_ahead'])}" if b["dates_ahead"] else "")
        + "\nИсточники: " + ", ".join(
            f"{s['id']} = {s['name']}" + (f" (иностранное издание, {s['country']})" if s.get("country") else "")
            for s in b["sources"])
        for b in blocks
    )
    # Пакетом (вдвое дешевле). Срок — 08:15 по Афинам при публикации по расписанию, иначе 25 минут.
    deadline = None
    if os.environ.get("POST_AT", "00:00") != "00:00":
        hh, mm = map(int, os.environ["POST_AT"].split(":"))
        deadline = dt.datetime.now(ATHENS).replace(hour=hh, minute=mm, second=0).timestamp() - 15 * 60
    names_all = names.hints_block(h for b in blocks for h in b.get("names", []))
    digest = llm.ask_batch(
        llm.SONNET, prompts.WRITE_SYSTEM,
        f"Дата выпуска: {ru_date(today)}.\n\nСюжеты вчерашней сводки (не повторяй без нового развития):\n{yest_txt}\n\nВчерашний список «Следим»:\n{prev_watch}\n\n{material}"
        + (f"\n\n{names_all}" if names_all else ""),
        llm.Digest, effort="medium", max_tokens=32000, deadline=deadline,
    )
    if not digest:
        raise SystemExit("Сводка не написана.")
    digest = proofread(digest.model_dump())
    # Словарь имён: явные ошибки исправляем сами, подозрительные падежи отмечаем в архиве
    names_fixed, names_warn = names.check(digest)
    for line in names_fixed:
        print(f"[daily] словарь имён: {line}")
    for w in names_warn:
        print(f"[daily] словарь имён, проверить падеж: {w}")
    repeats = repeated_main(digest, past)
    for h in repeats:
        print(f"[daily] ВНИМАНИЕ: в «Главном» похоже на прошлую сводку: {h}")

    return {
        "date": str(today),
        "weather": weather(),
        "digest": digest,
        "stories": blocks,
        "links": {s["id"]: s for b in blocks for s in b["sources"]},
        "feeds": report,
        "repeat_main": repeats,
        "names_fixed": names_fixed,
        "names_check": names_warn,
        "cost_usd": round(llm.spent["usd"], 4),
        "calls": llm.spent["calls"],
    }


def _strings(obj, path=()):
    """Все строки сводки с их адресом внутри словаря."""
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k != "source_ids":
                yield from _strings(v, path + (k,))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _strings(v, path + (i,))


def apply_fixes(digest: dict, fixes) -> list[str]:
    """Заменяет ошибочные куски на исправленные. Берёт только осторожные правки:
    не короче 4 букв, только целыми словами и только если кусок встречается в сводке не больше двух раз
    (частое сочетание — скорее всего не ошибка, а обычные слова)."""
    done = []
    for f in fixes:
        wrong, right = f.wrong.strip(), f.right.strip()
        if len(wrong) < 4 or not right or wrong == right or abs(len(wrong) - len(right)) > 15 or len(wrong) > 80:
            continue
        pattern = re.compile(r"(?<!\w)" + re.escape(wrong) + r"(?!\w)")
        hits = [(path, text) for path, text in _strings(digest) if pattern.search(text)]
        if not hits or sum(len(pattern.findall(t)) for _, t in hits) > 2:
            continue
        for path, text in hits:
            node = digest
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = pattern.sub(lambda _m: right, text)
        done.append(f"{wrong} -> {right}")
    return done


def proofread(digest: dict) -> dict:
    """Дешёвая вычитка на грамотность (Haiku, около $0,001 за выпуск)."""
    texts = [t for _, t in _strings(digest) if len(t) > 3]
    listing = "\n".join(f"[{n}] {t}" for n, t in enumerate(texts, 1))
    try:
        res = llm.ask(llm.HAIKU, prompts.PROOF_SYSTEM, listing, llm.Proof, effort="low", max_tokens=4000)
    except Exception as e:  # вычитка не должна ломать выпуск
        print(f"[daily] вычитка не удалась: {e}")
        return digest
    if res:
        for line in apply_fixes(digest, res.fixes):
            print(f"[daily] корректор: {line}")
    return digest


# ---------- Оформление для Telegram ----------

def _refs(data: dict, ids: list[str], blocked: list[str]) -> list[str]:
    e, seen, out = html.escape, set(), []
    for sid in ids:
        s = data["links"].get(sid)
        if not s or s["name"] in seen:
            continue
        seen.add(s["name"])
        if any(dom in s["url"] or dom in s.get("home", "") for dom in blocked):
            out.append(e(s["name"]))
        else:
            out.append(f'<a href="{e(s["url"], quote=True)}">{e(s["name"])}</a>')
    return out


def _bullet(data: dict, b: dict, blocked: list[str]) -> str:
    e = html.escape
    refs = _refs(data, b["source_ids"], blocked)
    label = f"<b>{e(b['label'])}.</b> " if b["label"] else ""
    tail = f" ({', '.join(refs)})" if refs else ""
    return f"• {label}{e(b['text'])}{tail}"


def render(data: dict) -> list[str]:
    """Возвращает список сообщений (каждое до 4000 знаков)."""
    e = html.escape
    blocked = feeds.no_link_domains()
    d = data["digest"]
    day = dt.date.fromisoformat(data["date"])
    hh, mm = map(int, POST_TIME.split(":"))
    now_a = dt.datetime.combine(day, dt.time(hh, mm), ATHENS)
    # Заголовок и время можно переопределить в архиве (например, для позднего выпуска)
    title = data.get("header_title", "АГОРА · УТРЕННЯЯ СВОДКА")
    when = f"{ru_date(day)} · Афины {now_a:%-H:%M} · Москва {now_a.astimezone(MOSCOW):%-H:%M}"
    if data.get("header_no_time"):
        when = ru_date(day)
    head = [f"<b>{e(title)}</b>", when]
    if data.get("weather"):
        head.append(data["weather"])

    parts = ["\n".join(head), "<b>ГЛАВНОЕ</b>"]
    for i, m in enumerate(d["main"], 1):
        refs = _refs(data, m["source_ids"], blocked)
        src = f"\n<i>Источники: {', '.join(refs)}</i>" if refs else ""
        parts.append(
            f"<b>{i}. {e(m['headline'])}</b>\n{e(m['lead'])}\n"
            f"<blockquote expandable>{e(m['details'])}</blockquote>{src}"
        )
    msg1 = "\n\n".join(parts)

    parts = []
    if d["mood"]:
        parts.append("<b>ЧТО ДУМАЮТ ГРЕКИ</b>\n\n" + "\n".join(_bullet(data, b, blocked) for b in d["mood"]))
    if d["agenda"]:
        parts.append("<b>СЕГОДНЯ В ПОВЕСТКЕ</b>\n\n" + "\n".join(_bullet(data, b, blocked) for b in d["agenda"]))
    secs = sorted(d["brief"], key=lambda s: BRIEF_ORDER.index(s["title"]))
    if secs:
        parts.append("<b>КОРОТКО</b>\n\n" + "\n\n".join(
            f"<b>{e(s['title'])}</b>\n" + "\n".join(_bullet(data, b, blocked) for b in s["bullets"]) for s in secs
        ))
    if d["athens"]:
        parts.append("<b>АФИНЫ СЕГОДНЯ</b>\n\n" + "\n".join(_bullet(data, b, blocked) for b in d["athens"]))
    if d["watch"]:
        parts.append("<b>СЛЕДИМ</b>\n\n" + "\n".join(f"• {e(w)}" for w in d["watch"]))

    messages: list[str] = []
    for block in [msg1] + parts:  # складываем разделы в сообщения по видимой длине
        for piece in telegram.split(block):
            if messages and telegram.visible_len(messages[-1]) + telegram.visible_len(piece) + 2 <= telegram.LIMIT:
                messages[-1] += "\n\n" + piece
            else:
                messages.append(piece)
    return messages


def wait_until(post_at: str) -> None:
    hh, mm = map(int, post_at.split(":"))
    now = dt.datetime.now(ATHENS)
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    delay = (target - now).total_seconds()
    if 0 < delay < 3 * 3600:
        print(f"[daily] жду {int(delay)} с до {post_at} по Афинам")
        time.sleep(delay)


def preview_html(messages: list[str]) -> str:
    bubbles = "".join(
        f'<div class="b"><div class="t">{m}</div><div class="n">часть {i} из {len(messages)} · {len(m)} знаков</div></div>'
        for i, m in enumerate(messages, 1)
    )
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width,initial-scale=1"><title>Агора: превью</title><style>'
        "body{margin:0;background:#dfe7ee;font:16px/1.4 -apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#111}"
        ".w{max-width:560px;margin:0 auto;padding:12px}.b{background:#fff;border-radius:14px 14px 14px 4px;"
        "padding:10px 12px 6px;margin:0 0 10px;box-shadow:0 1px 1px rgba(0,0,0,.12)}"
        ".t{white-space:pre-wrap;overflow-wrap:anywhere}.t a{color:#2a7fd0;text-decoration:none}.t i{color:#5b6773}"
        ".t blockquote{margin:4px 0;padding:2px 0 2px 10px;border-left:3px solid #2a7fd0;background:#f1f6fb}"
        ".n{font-size:11px;color:#8a97a3;text-align:right}</style></head><body><div class='w'>"
        f"{bubbles}</div></body></html>"
    )


def save(data: dict, today: dt.date) -> None:
    ARCHIVE.mkdir(exist_ok=True)
    (ARCHIVE / f"{today}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")


def publish(data: dict, messages: list[str], today: dt.date) -> None:
    """Отправляет сводку и записывает номер КАЖДОГО поста сразу после отправки.
    Если Telegram оборвётся посреди сводки, в архиве уже будет отметка «начали публиковать»,
    и повторный запуск не выложит сводку второй раз (а Лене придёт сообщение о сбое)."""
    if os.environ.get("REPLACE") == "yes" and data.get("sent_ids"):
        telegram.delete(data["sent_ids"])  # заменить уже опубликованную версию
    data["sent_ids"] = []  # номера постов: чтобы потом можно было заменить или исправить
    for m in messages:
        for part in telegram.split(m):
            data["sent_ids"] += telegram.send_html(part)
            save(data, today)
            time.sleep(1)
    print(f"[daily] опубликовано в {telegram.chat_id()}")
    if os.environ.get("PUBLISH_PDF") != "no":  # PDF-версия сводки следом (Лена, 1.12.2026); без запросов к Claude
        try:
            pdf = daily_pdf.build(data, OUT / f"agora_svodka_{today}.pdf")
            telegram.send_pdf(pdf, daily_pdf.caption(data))
            print(f"[daily] PDF отправлен: {pdf.name}")
        except Exception as e:  # PDF не должен ломать выпуск: сводка уже в канале
            print(f"[daily] PDF не отправлен: {e}")
            try:
                alert.say(f"«Агора»: сводка вышла, но PDF-версия не отправилась ({e}).")
            except Exception:
                pass


def main() -> None:
    costs.track("сводка")
    today = dt.datetime.now(ATHENS).date()
    if os.environ.get("FROM_ARCHIVE"):  # переотправить уже собранную сводку без новых запросов к Claude
        today = dt.date.fromisoformat(os.environ["FROM_ARCHIVE"])
        data = json.loads((ARCHIVE / f"{today}.json").read_text("utf-8"))
    else:
        saved = ARCHIVE / f"{today}.json"
        if os.environ.get("SKIP_IF_SENT") == "yes" and saved.exists() \
                and json.loads(saved.read_text("utf-8")).get("sent_ids"):
            # запасной запуск по расписанию: сводка уже вышла, второй раз не собираем и не платим
            print(f"[daily] сводка за {today} уже опубликована, запасной запуск ничего не делает")
            return
        data = build(today)
    messages = [m.replace("ЕЛАС", "ЭЛАС") for m in render(data)]
    ARCHIVE.mkdir(exist_ok=True)
    OUT.mkdir(exist_ok=True)
    (ARCHIVE / f"{today}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    (OUT / "digest.html").write_text("\n\n<hr>\n\n".join(messages), "utf-8")
    (OUT / "preview.html").write_text(preview_html(messages), "utf-8")
    for m in messages:
        print("\n" + m)
    total = sum(len(m) for m in messages)
    print(f"\n[daily] сообщений: {len(messages)}, знаков: {total}, запросов к Claude: {data['calls']}, "
          f"расход: ${data['cost_usd']}")
    if os.environ.get("EDIT_SENT") == "yes":  # исправить уже опубликованную сводку на месте
        ids = list(data.get("sent_ids") or [])
        for m in messages:
            n = len(telegram.split(m))
            telegram.edit_html(ids[:n], m)
            ids = ids[n:]
        print(f"[daily] опубликованная сводка за {today} исправлена")
    elif os.environ.get("PUBLISH") == "yes":
        wait_until(os.environ.get("POST_AT", POST_TIME))
        publish(data, messages, today)
        if data.get("repeat_main"):  # подсказать Лене, что стоит взглянуть (сводка уже вышла)
            try:
                alert.say("«Агора»: в «Главном» сегодня, похоже, повтор прошлой сводки: "
                          + "; ".join(data["repeat_main"]) + ". Если нужно, напишите Claude, он поправит пост.")
            except Exception as e:  # уведомление не должно ломать выпуск
                print(f"[daily] не удалось предупредить о повторе: {e}")
    else:
        print("[daily] PUBLISH не включён — в канал ничего не отправлено")


if __name__ == "__main__":
    main()
