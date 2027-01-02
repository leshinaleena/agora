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

from . import alert, costs, daily_pdf, feeds, llm, namecheck, names, prompts, telegram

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


# Страны и премьер есть почти в каждом заголовке: по ним одним сюжеты не считаем одинаковыми
# (26.12 заявление Дендиаса на Косе отброшено как повтор «Турция и Греция: S-400, Ирак и F-35»).
COMMON_PREFIXES = ("грец", "греч", "грек", "турц", "турец", "кипр", "росси", "мицот", "афин")


def _rare(text: str) -> set[str]:
    return {w for w in _words(text) if not w.startswith(COMMON_PREFIXES)}


def seen_before(title: str, topics: list[str]) -> str:
    """Самый похожий прошлый сюжет, если он тот же; иначе пустая строка."""
    mine = _rare(title)

    def same(t: str) -> bool:
        other = _rare(t)
        need = min(2, len(mine), len(other))  # хотя бы два своих слова, если они есть
        return need > 0 and len(mine & other) >= need and similarity(title, t) >= REPEAT_SIM

    return max((t for t in topics if same(t)), key=lambda t: similarity(title, t), default="")


OLD_DAYS = 5  # событие старше — точно старое; свежее, о котором мы не писали, решает автор сводки
# Важное, о котором мы не писали, ждём дольше: 30.12 отброшено «гражданство для потомков диаспоры»
# (закон от 23.12, о нём писали 29.12).
OLD_DAYS_IMPORTANT = 14


def too_old(event_date: str, today: dt.date, days: int = OLD_DAYS) -> bool:
    try:
        return (today - dt.date.fromisoformat(event_date)).days > days
    except ValueError:  # дата не ясна — это ещё не значит, что событие старое
        return False


def closest(title: str, topics: list[str], n: int = 3) -> list[str]:
    """Самые похожие прошлые сюжеты: по ним автор сводки решает, писали ли мы уже об этом."""
    near = [t for t in dict.fromkeys(topics) if similarity(title, t) >= 0.25]
    return sorted(near, key=lambda t: -similarity(title, t))[:n]


def later_update(chosen: list, items: list):
    """Самая поздняя заметка о том же событии, вышедшая заметно позже выбранных. Бесплатно.
    26.12 взяли три дневные заметки «спасли 65», а вечерние с уточнением «69» остались в списке."""
    if not chosen:
        return None
    newest = max(it.published for it in chosen)
    keys = [feeds._title_key(it.title) for it in chosen]
    later = []
    for it in items:
        if it.extra.get("signal") or it.published < newest + 2 * 3600:
            continue
        key = feeds._title_key(it.title)
        if any(len(key & k) >= 3 and len(key & k) >= 0.5 * min(len(key), len(k)) for k in keys):
            later.append(it)
    # Страницы Google News не всегда открываются — сначала берём обычные издания
    return max(later, key=lambda it: (not it.via, it.published), default=None)


def stamp_of(it) -> str:
    return dt.datetime.fromtimestamp(it.published, ATHENS).strftime("%d.%m %H:%M")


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


MIN_STORIES = 4  # меньше прочитанных сюжетов — сводку не публикуем (7 и 11.12 вышли пустыми)
REPEAT_DAYS = 14  # сколько дней назад искать тот же сюжет (11.12 в «Главное» попала поездка конца ноября)
LISTING_MAX_CHARS = 450_000  # примерно 300 тыс. токенов: больше Haiku на отборе уже ненадёжен
# Запрос к Haiku длиннее 100 тыс. токенов стоит в 5 раз дороже, поэтому список для отбора делим на части.
# В наших списках 1 токен — около 1,56–1,6 знака, значит 125 тыс. знаков — это до 80 тыс. токенов плюс задание.
PART_MAX_CHARS = 125_000
WEEKDAYS_SHORT = "пн вт ср чт пт сб вс".split()
WEEKDAY_FORMS = {  # «во вторник», «вторник», «в субботу» и т.п. -> номер дня недели
    "понедельник": 0, "вторник": 1, "сред": 2, "четверг": 3, "пятниц": 4, "суббот": 5, "воскресень": 6,
}


# Штампы из правил живого языка (prompts.EDITORIAL): бесплатная проверка вместо платного «хьюманайзера»
STAMPS = re.compile(
    r"важно отметить|стоит (?:отметить|подчеркнуть)|не просто \w+, а|на самом деле|ключев\w+|знаков\w+|"
    r"\bявля\w+|осуществл\w+|\bданн(?:ый|ая|ое|ые|ого|ой|ом|ых)\b|в рамках|на сегодняшний день|в связи с тем,? что|"
    r"позволя\w+|на ежедневной основе|по данным сми",
    re.I,
)


def stamps(digest: dict) -> list[str]:
    """Штампы и канцелярит в готовом тексте: «является» -> «…главный кандидат является…»."""
    out = []
    for _, text in _strings(digest):
        for m in STAMPS.finditer(text):
            a, b = max(0, m.start() - 30), min(len(text), m.end() + 30)
            out.append(f"«{m.group(0)}»: …{text[a:b]}…")
    return out


def missed_by_us(items: list, digest: dict) -> list[str]:
    """Темы канала-конкурента за сутки, которых нет в нашей сводке (Haiku, около $0,002)."""
    comp = [i for i in items if i.extra.get("competitor")]
    if not comp:
        return []
    posts = "\n".join(f"{i.id} | {i.summary[:400] or i.title}" for i in comp)
    ours = "\n".join(t for _, t in _strings(digest))
    try:
        res = llm.ask(llm.HAIKU, prompts.COVER_SYSTEM, f"Посты конкурента:\n{posts}\n\nНаша сводка:\n{ours}",
                      llm.Coverage, effort="low", max_tokens=4000)
    except Exception as e:  # сверка не должна ломать выпуск
        print(f"[daily] сверка с конкурентом не удалась: {e}")
        return []
    links = {i.id: i.link for i in comp}
    out = []
    for m in (res.missed if res else []):
        link = next((links[norm_id(p)] for p in m.post_ids if norm_id(p) in links), "")
        out.append(f"{m.topic} {link}".strip())
    return out


def calendar(today: dt.date, days: int = 14) -> str:
    """Календарь на две недели вперёд для моделей: Haiku путал дни недели (11.12: «вторник, 16 декабря»)."""
    return ", ".join(
        f"{WEEKDAYS_SHORT[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"
        for d in (today + dt.timedelta(days=k) for k in range(days))
    )


DATE_WEEKDAY_RE = re.compile(
    r"(\d{1,2})\s+(" + "|".join(MONTHS) + r")\W{1,4}(?:во?\s+)?(понедельник|вторник|сред\w*|четверг|пятниц\w*|суббот\w*|воскресень\w*)"
    r"|(понедельник|вторник|сред\w*|четверг|пятниц\w*|суббот\w*|воскресень\w*)\W{1,4}(\d{1,2})\s+(" + "|".join(MONTHS) + r")",
    re.I,
)


def date_mismatches(digest: dict, today: dt.date) -> list[str]:
    """Места, где число и день недели не совпадают с календарём («вторник, 16 декабря» в 2026 году)."""
    out = []
    for _, text in _strings(digest):
        for m in DATE_WEEKDAY_RE.finditer(text):
            day, month, wd = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(5), m.group(6), m.group(4))
            mon = MONTHS.index(month.lower()) + 1
            # ближайший год: в декабре «4 января» — следующий, в январе «30 декабря» — прошлый
            year = today.year + (1 if mon < today.month - 6 else -1 if mon > today.month + 6 else 0)
            try:
                real = dt.date(year, mon, int(day)).weekday()
            except ValueError:
                continue
            said = next(v for k, v in WEEKDAY_FORMS.items() if wd.lower().startswith(k))
            if said != real:
                out.append(f"«{m.group(0)}»: {day} {month} — это {WEEKDAYS[real]}")
    return out


def norm_id(raw) -> str:
    """Номер заметки в виде n123, как бы его ни записала модель: «n123», «N123», «123», «#n123», « n123 »."""
    m = re.search(r"\d+", str(raw))
    return f"n{int(m.group())}" if m else str(raw).strip()


def listing_of(items: list, summary_chars: int) -> str:
    """Список заметок для отбора: номер | издание | заголовок | начало анонса."""
    return "\n".join(
        f"{i.id} | {'[сигнал] ' if i.extra.get('signal') else ''}{i.source} | {i.title}"
        + (f" | {i.summary[:summary_chars]}" if summary_chars and i.summary else "")
        for i in items
    )


def select_stories(items: list, summary_chars: int, yest_txt: str, pool: list | None = None) -> list:
    """Отбор сюжетов. Короткий список — одним запросом. Длинный — частями, а потом финальный отбор
    тем же заданием из заметок, которые прошли первый круг (он же соединяет один сюжет из разных частей)."""
    head = f"Сюжеты вчерашней сводки:\n{yest_txt}\n\n"

    def ask(part: list, chars: int, note: str) -> list:
        sel = llm.ask(llm.HAIKU, prompts.SELECT_SYSTEM, f"{head}{note}\n{listing_of(part, chars)}",
                      llm.Selection, effort="medium")
        return sel.stories if sel else []

    n = -(-len(listing_of(items, summary_chars)) // PART_MAX_CHARS)
    pool = [] if pool is None else pool
    pool.clear()  # что дошло до финального отбора: сохраняем в архив, чтобы было видно, почему новости нет
    if n <= 1:
        pool.extend(items)
        return ask(items, summary_chars, "Заметки за сутки:")
    by_id = {i.id: i for i in items}
    picked: dict = {}
    for k in range(n):
        part = items[k::n]  # через одну: в каждой части есть все издания
        ids = {i.id for i in part}
        for _ in range(2):  # Haiku иногда сдаётся и возвращает пустой ответ — тогда спрашиваем ещё раз
            stories = ask(part, summary_chars, f"Заметки за сутки (часть {k + 1} из {n}, остальные разбираются отдельно):")
            good = [[i for i in map(norm_id, st.item_ids) if i in ids][:5] for st in stories]
            good = [g for g in good if g]
            if len(good) >= MIN_STORIES:
                break
        else:
            print(f"[daily] ВНИМАНИЕ: часть {k + 1} из {n} дала мало сюжетов: {len(good)}")
        print(f"[daily] часть {k + 1} из {n}: заметок {len(part)}, сюжетов {len(good)}")
        for g in good:
            picked.update((i, by_id[i]) for i in g)
    print(f"[daily] в финальный отбор прошло заметок: {len(picked)}")
    if not picked:
        return []
    pool.extend(picked.values())
    return ask(list(picked.values()), 150, "Заметки за сутки, прошедшие первый отбор:")


def build(today: dt.date) -> dict:
    items, report = feeds.collect()
    print(f"[daily] лент: {len(report)}, свежих заметок: {len(items)}")
    for name, status in report.items():
        print(f"   {name}: {status}")
    if len(items) < 15:
        raise SystemExit("Слишком мало свежих заметок — похоже, ленты не открываются. Сводка не собрана.")
    items, dropped = feeds.prefilter(items)
    # Полный список заметок — в файл запуска на GitHub (хранится 90 дней): по нему видно, видел ли бот новость
    OUT.mkdir(exist_ok=True)
    (OUT / "notes.txt").write_text("\n".join(f"{it.source} | {it.title} | {it.link}" for it in items), "utf-8")
    by_id = {i.id: i for i in items}
    print(f"[daily] после отсева: {len(items)} заметок (убрано: "
          + ", ".join(f"{k} {v}" for k, v in dropped.items()) + ")")
    skipped: list[str] = []  # что отброшено и почему — для записки редактору

    prev = previous(today)
    past = recent(today, REPEAT_DAYS)
    cal = calendar(today)
    topics = past_topics(past)
    yest_txt = "\n".join(f"- {t}" for t in headlines_of(prev)) or "(нет)"
    prev_watch = "\n".join(f"- {w}" for w in (prev.get("digest") or {}).get("watch", [])) or "(нет)"

    # 1. Haiku отбирает сюжеты по заголовкам
    # Список заметок для отбора. Заметок за сутки уже 3000–3500, с анонсами по 150 знаков это 400–500 тыс.
    # токенов, и на таком объёме Haiku иногда сдаётся: вместо 12–18 сюжетов возвращает один пустой
    # (7.12: ввод 384 тыс., вывод 69 токенов; 11.12: ввод 507 тыс., вывод 61). Поэтому анонс короче,
    # а при повторе — одни заголовки (вдвое-втрое меньше текста).
    def usable(st) -> bool:
        """Есть ли у сюжета хоть одна найденная заметка обычного издания (не Telegram)."""
        return any((it := by_id.get(norm_id(i))) and not it.extra.get("signal") for i in st.item_ids)

    # Если отбор дал меньше MIN_STORIES годных сюжетов, повторяем его один раз по одним заголовкам;
    # не вышло и так — останавливаемся (7 и 11.12 пустая сводка ушла в канал).
    first = next((c for c in (80, 40) if len(listing_of(items, c)) <= LISTING_MAX_CHARS), 0)
    pool: list = []
    for attempt, summary_chars in ((1, first), (2, 0)):
        print(f"[daily] список для отбора: анонс {summary_chars} знаков, "
              f"{len(listing_of(items, summary_chars))} знаков всего")
        stories = sorted(select_stories(items, summary_chars, yest_txt, pool), key=lambda s: -s.importance)[:25]
        ok = sum(usable(st) for st in stories)
        print(f"[daily] отбор, попытка {attempt}: сюжетов {len(stories)}, с найденными заметками {ok}")
        if ok >= MIN_STORIES:
            break
        bad = [i for st in stories for i in st.item_ids if norm_id(i) not in by_id][:15]
        if bad:
            print(f"[daily] номера заметок, которых нет в списке: {bad}")
    else:
        raise SystemExit(f"Отбор сюжетов не удался: найдено {ok} сюжетов из {len(stories)}. Пустую сводку не публикую.")

    # 2. Haiku читает статьи по каждому сюжету
    blocks = []
    originals: dict[str, str] = {}  # тексты статей по номерам заметок: с ними сверяем имена готовой сводки
    for n, st in enumerate(stories, 1):
        chosen, seen = [], set()
        for iid in st.item_ids:
            it = by_id.get(norm_id(iid))
            # Telegram-каналы — только сигнал: факты и ссылки берём из изданий
            if it and not it.extra.get("signal") and it.source not in seen:
                chosen.append(it)
                seen.add(it.source)
            if len(chosen) == 3:
                break
        if not chosen:  # сюжет есть только в Telegram-канале — не подтверждён, не берём
            print(f"[daily] без подтверждения изданием, пропущен: {st.working_title}")
            skipped.append(f"{st.working_title}: только Telegram, изданиями не подтверждено")
            continue
        if fresh := later_update(chosen, items):
            print(f"[daily] добавлено позднее уточнение: {fresh.source} | {fresh.title}")
            chosen.append(fresh)
        articles = {it.id: f"{it.title}\n{feeds.read_article(it)}" for it in chosen}
        originals.update(articles)
        texts = "\n\n".join(
            f"=== {it.id} | {it.source} | вышло {stamp_of(it)} | {articles[it.id]}" for it in chosen
        )
        # Словарь имён: только строки для тех, кто упомянут в этих статьях (дёшево и точно)
        name_hints = names.hints(texts)
        notes = llm.ask(
            llm.HAIKU, prompts.NOTES_SYSTEM,
            f"Дата выпуска: {ru_date(today)}. Календарь: {cal}.\n\n"
            f"Вчерашняя сводка:\n{yest_txt}\n\nСюжет: {st.working_title}\n\n{texts}"
            + (f"\n\n{names.hints_block(name_hints)}" if name_hints else ""),
            llm.Notes, effort="low",
        )
        if not notes:
            continue
        # Повторы проверяет код, а не только модель: сюжет из прошлых сводок без нового — не берём,
        # с новым — берём как продолжение, но с пониженной важностью, чтобы не попал в «Главное».
        before = seen_before(st.working_title, topics)
        limit = OLD_DAYS_IMPORTANT if st.importance >= 3 else OLD_DAYS
        if notes.old_news and (before or too_old(notes.event_date, today, limit)):
            print(f"[daily] старое событие без нового, пропущен: {st.working_title} ({notes.event_date or 'дата ?'})")
            skipped.append(f"{st.working_title}: событие старое ({notes.event_date or 'дата не ясна'}), нового нет")
            continue
        if before and not notes.is_new:
            print(f"[daily] повтор без нового, пропущен: {st.working_title} (было: {before})")
            skipped.append(f"{st.working_title}: уже было («{before}»), нового нет")
            continue
        # Модель считает, что нового нет, а в прошлых сводках такого не видно: не выбрасываем молча,
        # решает автор сводки (26.12 так потеряли утечку в Snappi и россиян в греческих тюрьмах).
        doubtful = notes.old_news or not notes.is_new
        if doubtful and st.importance < 3:
            skipped.append(f"{st.working_title}: нового нет, важность {st.importance}")
            continue
        one_source = len(chosen) == 1
        importance = min(st.importance, 3) if (before or one_source or doubtful) else st.importance
        blocks.append({
            "n": n, "title": st.working_title, "rubric": st.rubric,
            "importance": importance, "seen_before": before, "one_source": one_source,
            "doubtful": doubtful, "similar": closest(st.working_title, topics) if doubtful else [],
            "event_date": notes.event_date,
            "facts": notes.facts, "disagreement": notes.disagreement, "dates_ahead": notes.dates_ahead,
            "names": name_hints,
            "sources": [
                {"id": it.id, "name": it.source, "url": it.link, "title": it.title, "home": it.extra.get("home", ""),
                 "country": feeds.country_of(it)}
                for it in chosen
            ],
        })

    if sum(not b["doubtful"] for b in blocks) < MIN_STORIES:
        # Лучше не выйти (Лене придёт сообщение о сбое, запасной запуск попробует ещё раз), чем выйти пустой
        raise SystemExit(f"Прочитано только {len(blocks)} сюжетов из {len(stories)}. Пустую сводку не публикую.")

    # 3. Sonnet пишет сводку
    material ="\n\n".join(
        f"Сюжет {b['n']}: {b['title']} [рубрика {b['rubric']}, важность {b['importance']}]\n"
        + (f"ПРОДОЛЖЕНИЕ: в прошлых сводках уже было «{b['seen_before']}». Пиши только новое за сутки; "
           "в «Главное» — только если сегодня случилось новое крупное событие (решение, голосование, арест, жертвы).\n"
           if b.get("seen_before") else "")
        + ("ОДИН ИСТОЧНИК: не ставь в «Главное».\n" if b.get("one_source") else "")
        + (f"ПОД ВОПРОСОМ (дата события: {b['event_date'] or 'не ясна'}): возможно, это уже не новость."
           + (f" Похожее мы публиковали: {'; '.join(b['similar'])}." if b["similar"] else "") + "\n"
           if b.get("doubtful") else "")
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
        f"Дата выпуска: {ru_date(today)}.\nКалендарь: {cal}.\n\nСюжеты вчерашней сводки (не повторяй без нового развития):\n{yest_txt}\n\nВчерашний список «Следим»:\n{prev_watch}\n\n{material}"
        + (f"\n\n{names_all}" if names_all else ""),
        llm.Digest, effort="medium", max_tokens=32000, deadline=deadline,
    )
    if not digest:
        raise SystemExit("Сводка не написана.")
    digest = proofread(digest.model_dump())
    # Сюжеты «под вопросом», которые автор не взял, убираем: иначе завтра они считались бы опубликованными
    used = {norm_id(i) for i in _source_ids(digest)}
    for b in [b for b in blocks if b["doubtful"] and not any(s["id"] in used for s in b["sources"])]:
        blocks.remove(b)
        skipped.append(f"{b['title']}: не новость ({b['event_date'] or 'дата не ясна'}), решил автор сводки")
    # Словарь имён: явные ошибки исправляем сами, подозрительные падежи отмечаем в архиве
    names_fixed, names_warn = names.check(digest)
    for line in names_fixed:
        print(f"[daily] словарь имён: {line}")
    for w in names_warn:
        print(f"[daily] словарь имён, проверить падеж: {w}")
    # Имена, которых нет в словаре, сверяем с текстами статей
    try:
        orig_fixed, orig_doubt = namecheck.run(digest, blocks, originals, past)
    except Exception as e:  # сверка не должна ломать выпуск
        print(f"[daily] сверка имён не удалась: {e}")
        orig_fixed, orig_doubt = [], []
    for w in orig_fixed:
        print(f"[daily] сверка имён, исправлено: {w}")
    for w in orig_doubt:
        print(f"[daily] сверка имён, под вопросом: {w}")
    repeats = repeated_main(digest, past)
    for h in repeats:
        print(f"[daily] ВНИМАНИЕ: в «Главном» похоже на прошлую сводку: {h}")
    dates_bad = date_mismatches(digest, today)
    for w in dates_bad:
        print(f"[daily] ВНИМАНИЕ: дата и день недели не сходятся: {w}")
    stamp_list = stamps(digest)
    for w in stamp_list:
        print(f"[daily] штамп: {w}")
    missed = missed_by_us(items, digest)
    for w in missed:
        print(f"[daily] у конкурента было, у нас нет: {w}")
    one_src = {s["id"] for b in blocks if b.get("one_source") for s in b["sources"]}
    main_one = [m["headline"] for m in digest.get("main", []) if m["source_ids"] and set(m["source_ids"]) <= one_src]

    return {
        "date": str(today),
        "weather": weather(),
        "digest": digest,
        "stories": blocks,
        "pool": [f"{it.source} | {it.title}" for it in pool],
        "links": {s["id"]: s for b in blocks for s in b["sources"]},
        "feeds": report,
        "repeat_main": repeats,
        "names_fixed": names_fixed,
        "names_check": names_warn,
        "names_original": {"fixed": orig_fixed, "doubt": orig_doubt},
        "editor": {"skipped": skipped, "dropped": dropped, "dates": dates_bad, "main_one_source": main_one,
                   "missed": missed, "stamps": stamp_list},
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


def _source_ids(obj):
    """Номера заметок, на которые ссылается готовая сводка."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from v if k == "source_ids" else _source_ids(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _source_ids(v)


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
    more = f"\n<blockquote expandable>{e(b['details'])}</blockquote>" if b.get("details") else ""
    return f"• {label}{e(b['text'])}{tail}{more}"


def _bullets(data: dict, lst: list[dict], blocked: list[str]) -> str:
    """Пункты подряд; с подробностями — через пустую строку (по ним сводка делится на посты)."""
    sep = "\n\n" if any(b.get("details") for b in lst) else "\n"
    return sep.join(_bullet(data, b, blocked) for b in lst)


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
        parts.append("<b>ЧТО ДУМАЮТ ГРЕКИ</b>\n\n" + _bullets(data, d["mood"], blocked))
    if d["agenda"]:
        parts.append("<b>СЕГОДНЯ В ПОВЕСТКЕ</b>\n\n" + _bullets(data, d["agenda"], blocked))
    secs = sorted(d["brief"], key=lambda s: BRIEF_ORDER.index(s["title"]))
    if secs:
        parts.append("<b>КОРОТКО</b>\n\n" + "\n\n".join(
            f"<b>{e(s['title'])}</b>\n" + _bullets(data, s["bullets"], blocked) for s in secs
        ))
    if d["athens"]:
        parts.append("<b>АФИНЫ СЕГОДНЯ</b>\n\n" + _bullets(data, d["athens"], blocked))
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


def editor_note(data: dict) -> str:
    """Записка редактору (Лене в личку, не в канал): что отброшено, что не открылось, что проверить."""
    ed = data.get("editor") or {}
    lines = [f"«Агора», сводка {data['date']}: записка редактору (не для публикации)."]
    if ed.get("main_one_source"):
        lines.append("\nПроверить: в «Главном» сюжет из одного издания: " + "; ".join(ed["main_one_source"]))
    if ed.get("dates"):
        lines.append("\nПроверить даты: " + "; ".join(ed["dates"]))
    if data.get("repeat_main"):
        lines.append("\nВозможный повтор в «Главном»: " + "; ".join(data["repeat_main"]))
    if data.get("names_check"):
        lines.append("\nИмена, проверить падеж: " + "; ".join(data["names_check"][:5]))
    orig = data.get("names_original") or {}
    if orig.get("doubt"):
        lines.append("\nИмена, не сошлись с оригиналом: " + "; ".join(orig["doubt"][:10]))
    if orig.get("fixed"):
        lines.append("\nИмена, исправлены по оригиналу: " + "; ".join(orig["fixed"][:10]))
    if ed.get("missed"):
        lines.append("\nУ «Русских в Афинах» было, у нас нет:\n" + "\n".join(f"• {s}" for s in ed["missed"][:10]))
    if ed.get("stamps"):
        lines.append("\nШтампы в тексте:\n" + "\n".join(f"• {s}" for s in ed["stamps"][:8]))
    if ed.get("skipped"):
        lines.append("\nИсключено:\n" + "\n".join(f"• {s}" for s in ed["skipped"][:12]))
    bad = [f"{k} ({v})" for k, v in (data.get("feeds") or {}).items() if not str(v).startswith("ok") and k != "(собрано днём)"]
    if bad:
        lines.append("\nНе открылись ленты: " + ", ".join(bad))
    if ed.get("dropped"):
        lines.append("\nДо отбора убрано: " + ", ".join(f"{k} {v}" for k, v in ed["dropped"].items()))
    lines.append(f"\nЗапросов к Claude: {data.get('calls')}, расход ${data.get('cost_usd')}.")
    return "\n".join(lines)[:4000]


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
        if data.get("editor"):
            try:
                alert.say(editor_note(data))
            except Exception as e:  # записка не должна ломать выпуск
                print(f"[daily] записка редактору не отправлена: {e}")
    else:
        print("[daily] PUBLISH не включён — в канал ничего не отправлено")


if __name__ == "__main__":
    main()
