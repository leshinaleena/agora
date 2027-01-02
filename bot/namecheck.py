"""Сверка имён готовой сводки с оригиналом, до публикации.

1. Бесплатно: каждое имя из сводки ищем в текстах статей, по которым она написана. Греческие и латинские
   слова переводим в русские буквы и сравниваем («Δημητριάδης» = «Димитриадис», но не «Дименидис»).
2. Только по несовпавшим именам спрашиваем Haiku: одним запросом, с похожими словами из статей.
3. Ответу Haiku на слово не верим: исправляем, только если названный оригинал правда есть в статье
   и новое написание с ним сходится. Остальное не трогаем и показываем Лене в записке редактору.
"""
from __future__ import annotations

import difflib
import functools
import re
from dataclasses import dataclass, field

from . import llm, names, prompts

MAX_ASK = 60  # больше имён за раз не спрашиваем: запрос остаётся дешёвым
NEAR = 0.62  # с такой похожести слово из статьи того же сюжета считаем вероятным оригиналом
SAME = 0.5  # исправление должно остаться тем же именем, а не подменить человека другим

RU_WORD = re.compile(r"(?<![\w-])[А-ЯЁ][а-яё]{3,}(?!\w)")
ORIG_WORD = re.compile(r"[^\W\d_]{3,}")
# Обычные слова с большой буквы, которые переводят, а не передают по буквам: сверять нечего
COMMON = re.compile(
    r"Греци|Греческ|Афин|Турци|Турецк|Кипр|Росси|Российск|Украин|Росс|Москв|Москов|Европ|Еврокомисс|Евросоюз|"
    r"Герман|Франц|Париж|Итали|Испани|Британ|Великобритан|Англи|Польш|Польск|Румын|Болгар|Серб|Венгри|Бельги|Швеци|"
    r"Израил|Иран|Ирак|Сири|Ливи|Ливан|Египе|Кита|Инди|Индонез|Япони|Америк|Вашингтон|Саудовск|Арави|Персидск|"
    r"Мексик|Бразили|Средиземн|Эгейск|Чёрн|Черн|Восточн|Западн|Северн|Южн|Ближн|Восток|"
    r"Госдеп|Минобороны|Минфин|Минюст|Конгресс|Сенат|Совет|Закон|Конституц|Уголовн|Верховн|Рождеств|Нов(?:ый|ого) год|"
    r"Январ|Феврал|Март|Апрел|Июн|Июл|Август|Сентябр|Октябр|Ноябр|Декабр|"
    r"Анкар|Партия|Опрос|Миграц|Общество|Экономик|Политик|Безопасност"
)
FOREIGN = re.compile(r"[^\W\d_]+")


# ---------- Перевод в общий вид ----------

def key_ru(word: str) -> str:
    """Русское слово без мелочей, в которых написания законно расходятся (й/и, э/е, двойные буквы)."""
    w = word.lower()
    for a, b in (("ё", "е"), ("э", "е"), ("ы", "и"), ("й", "и"), ("я", "иа"), ("ю", "иу"), ("ь", ""), ("ъ", "")):
        w = w.replace(a, b)
    return _squeeze(w)


def _squeeze(w: str) -> str:
    return re.sub(r"(.)\1+", r"\1", w)


GREEK = [  # порядок важен: сначала сочетания; несколько вариантов — все допустимы
    ("τσ", ("ц", "ч")), ("τζ", ("дз", "дж", "ц")), ("μπ", ("б", "мб", "мп")), ("ντ", ("д", "нд", "нт")),
    ("γκ", ("г", "нг")), ("γγ", ("нг", "г")), ("γχ", ("нх",)), ("ου", ("у",)), ("αι", ("е", "аи")), ("ει", ("и", "еи")),
    ("οι", ("и", "ои")), ("υι", ("и",)),
    ("α", ("а",)), ("β", ("в", "б")), ("γ", ("г",)), ("δ", ("д",)), ("ε", ("е",)), ("ζ", ("з",)), ("η", ("и",)),
    ("θ", ("т", "ф")), ("ι", ("и",)), ("κ", ("к",)), ("λ", ("л",)), ("μ", ("м",)), ("ν", ("н",)), ("ξ", ("кс",)),
    ("ο", ("о",)), ("π", ("п",)), ("ρ", ("р",)), ("σ", ("с", "з", "ш")), ("τ", ("т",)), ("υ", ("и",)), ("φ", ("ф",)),
    ("χ", ("х", "г")), ("ψ", ("пс",)), ("ω", ("о",)),
]
LATIN = [
    ("sch", ("ш",)), ("tsch", ("ч",)), ("ch", ("ч", "х")), ("sh", ("ш",)), ("kh", ("х",)), ("th", ("т", "ф")),
    ("ph", ("ф",)), ("ts", ("ц",)), ("tz", ("ц", "дз")), ("ou", ("у",)), ("oo", ("у",)), ("ee", ("и",)),
    ("ck", ("к",)), ("dj", ("дж",)), ("a", ("а", "е")), ("b", ("б",)), ("c", ("к", "с", "дж")), ("ç", ("ч",)),
    ("d", ("д",)), ("e", ("е", "и")), ("f", ("ф",)), ("g", ("г", "дж")), ("ğ", ("г", "")), ("h", ("х", "г", "")),
    ("i", ("и",)), ("ı", ("и",)), ("j", ("дж", "и")), ("k", ("к",)), ("l", ("л",)), ("m", ("м",)), ("n", ("н",)),
    ("o", ("о",)), ("p", ("п",)), ("q", ("к",)), ("r", ("р",)), ("s", ("с", "з")), ("ş", ("ш",)), ("t", ("т",)),
    ("u", ("у", "а")), ("v", ("в",)), ("w", ("в", "у")), ("x", ("кс",)), ("y", ("и",)), ("z", ("з", "ц")),
]


def _base(ch: str) -> str:
    n = names.norm(ch)
    return ch.lower() if ch.lower() in "çğış" else n


@functools.lru_cache(maxsize=20000)
def keys_orig(word: str, limit: int = 48) -> list[str]:
    """Варианты русского чтения греческого или латинского слова, в том же виде, что key_ru."""
    # «άι», «ϊ» — раздельное чтение, но варианты «аи» и «е» всё равно проверяем оба
    w = "".join(_base(c) for c in word)
    greek = bool(re.search(r"[α-ω]", w))
    table = GREEK if greek else LATIN
    outs, i = [""], 0
    while i < len(w):
        rest = w[i:]
        if greek and re.match(r"[αε]υ", rest):  # αυ, ευ: «ав/аф», «ев/еф»
            v = "а" if rest[0] == "α" else "е"
            opts, step = (v + "в", v + "ф"), 2
        elif greek and re.match(r"γ(?:ι|υ|ει|οι)[αεοωυ]", rest):  # Γιώργος — Йоргос, Μαγιορκίνης — Майоркинис
            opts, step = ("и",), 3 if rest[1:3] in ("ει", "οι") else 2
        else:
            for src, dst in table:
                if rest.startswith(src):
                    opts, step = dst, len(src)
                    break
            else:
                opts, step = ("",), 1
        outs = [o + d for o in outs for d in opts][:limit * 4]
        i += step
    return list(dict.fromkeys(_squeeze(o) for o in outs))[:limit]


def _stem(key: str) -> str:
    """Основа без греческого окончания: «димитриадис», «димитриади» -> «димитриад»."""
    s = re.sub(r"(?:[аеиоу][сн]?)$", "", key)
    return s if len(s) >= 3 else key


def _stem_ru(key: str) -> str:
    """То же для русских падежей: «дименидиса», «дименидисом» -> «дименид»."""
    s = re.sub(r"[аеио]с(?:а|у|ом|е)$", "", key)
    return s if s != key and len(s) >= 3 else _stem(key)


def same_name(ru: str, orig: str) -> bool:
    """Русское слово (в любом падеже) — это то же имя, что слово из статьи."""
    r = key_ru(ru)
    for k in keys_orig(orig):
        s = _stem(k)
        if r.startswith(s) and len(r) - len(s) <= 5:
            return True
        if len(r) >= 4 and k.startswith(_stem(r)) and len(k) - len(_stem(r)) <= 3:
            return True
    return False


def likeness(ru: str, orig: str) -> float:
    r = _stem_ru(key_ru(ru))
    return max((difflib.SequenceMatcher(None, r, _stem(k)).ratio() for k in keys_orig(orig, 12)), default=0.0)


# ---------- Что проверять ----------

@dataclass
class Suspect:
    word: str
    context: str
    near: list[tuple[str, str]] = field(default_factory=list)  # (слово из статьи, кусок статьи вокруг)


def _walk(node, ids=()):
    """Все строки сводки вместе с номерами заметок пункта, в котором они стоят."""
    if isinstance(node, dict):
        ids = node.get("source_ids") or ids
        for k, v in node.items():
            if k != "source_ids" and not (k == "title" and "bullets" in node):  # названия разделов постоянные
                yield from _walk(v, ids)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v, ids)
    elif isinstance(node, str):
        yield node, tuple(ids)


def _capitals(text: str) -> dict[str, str]:
    """Слова статьи с большой буквы и кусок текста вокруг первого употребления."""
    out: dict[str, str] = {}
    for m in ORIG_WORD.finditer(text):
        w = m.group(0)
        if w[0].isupper() and not re.search(r"[а-яё]", w, re.I) and w not in out:
            out[w] = " ".join(text[max(0, m.start() - 30): m.end() + 30].split())
    return out


def _dictionary_words() -> set[str]:
    """Начала слов из names.yaml: эти написания Лена уже утвердила."""
    out = set()
    for e in names.entries():
        for w in re.findall(r"[А-ЯЁ][а-яё]{2,}", e["ru"]):
            out.add(_stem(key_ru(w)))
    return out


def _known(word: str, known: set[str]) -> bool:
    k = key_ru(word)
    return any(k.startswith(s) and len(k) - len(s) <= (4 if len(s) >= 5 else 2) for s in known)


def _sentence_start(text: str, pos: int) -> bool:
    before = text[:pos].rstrip(" «\"(—–-•")
    return not before or before[-1] in ".!?:;…"


def _nearest(word: str, pool: dict[str, str]) -> list[tuple[str, str]]:
    scored = sorted(((likeness(word, w), w) for w in pool), reverse=True)[:4]
    return [(w, pool[w]) for score, w in scored if score >= NEAR]


def suspects(digest: dict, blocks: list[dict], originals: dict[str, str], usual: set[str] = frozenset(),
             ordinary: set[str] = frozenset()) -> list[Suspect]:
    """Имена сводки, которых нет в статьях в таком написании. usual — имена, которые
    не раз были в прошлых сводках: их пропускаем, если в статье нет похожего, но другого слова.
    ordinary — слова, которые бывают и с маленькой буквы: в начале фразы это не имя."""
    group = {}  # номер заметки -> все заметки того же сюжета
    for b in blocks:
        ids = [s["id"] for s in b["sources"]]
        group.update((i, ids) for i in ids)
    caps = {i: _capitals(t) for i, t in originals.items()}
    everything = {w: c for part in caps.values() for w, c in part.items()}
    known = _dictionary_words()
    texts = [*_walk(digest)] + [(b["title"], tuple(s["id"] for s in b["sources"])) for b in blocks]
    found: dict[str, Suspect] = {}
    for text, ids in texts:
        pool: dict[str, str] = {}
        for i in {j for sid in ids for j in group.get(sid, [sid])}:
            pool.update(caps.get(i, {}))
        for m in RU_WORD.finditer(text):
            word = m.group(0)
            if word in found or COMMON.match(word) or _known(word, known) or any(same_name(word, w) for w in pool) \
                    or any(same_name(word, w) for w in everything):
                continue
            start = _sentence_start(text, m.start())
            if start and key_ru(word)[:5] in ordinary:  # «Защита», «Бюджет» в начале фразы — не имя
                continue
            near = _nearest(word, pool) or ([] if start else _nearest(word, everything))
            # Слово без похожего оригинала — обычно перевод («Греция» — Ελλάδα) или просто начало фразы
            if not near and (start or key_ru(word)[:5] in usual):
                continue
            context = " ".join(text[max(0, m.start() - 60): m.end() + 40].split())
            found[word] = Suspect(word, context, near)
    return sorted(found.values(), key=lambda s: not s.near)


def usual_words(days: list[dict], at_least: int = 4) -> set[str]:
    """Слова с большой буквы, которые были хотя бы в нескольких прошлых сводках."""
    count: dict[str, int] = {}
    for day in days:
        for k in {key_ru(m.group(0))[:5] for t, _ in _walk(day.get("digest") or {}) for m in RU_WORD.finditer(t)}:
            count[k] = count.get(k, 0) + 1
    return {k for k, n in count.items() if n >= at_least}


def ordinary_words(days: list[dict]) -> set[str]:
    """Слова, которые в сводках встречались с маленькой буквы, то есть не имена."""
    return {key_ru(w)[:5] for day in days for t, _ in _walk(day.get("digest") or {})
            for w in re.findall(r"(?<![\w-])[а-яё]{4,}", t)}


def foreign_letters(digest: dict) -> list[str]:
    """Слова, где остались греческие или другие чужие буквы («δεδομένο»): читатель их не прочтёт."""
    bad = [m.group(0) for t, _ in _walk(digest) for m in FOREIGN.finditer(t)
           if re.search(r"[^a-zа-яёA-ZА-ЯЁ\u00c0-\u024f]", m.group(0))]
    return list(dict.fromkeys(bad))


# ---------- Вопрос к Haiku и исправление ----------

def _question(items: list[Suspect]) -> str:
    out = []
    for n, s in enumerate(items, 1):
        near = "\n".join(f"   в статье: {w} — «…{c}…»" for w, c in s.near) or "   похожего слова в статье нет"
        out.append(f"[{n}] {s.word} — «…{s.context}…»\n{near}")
    return "\n".join(out)


def accepted(word: str, original: str, right: str, originals: dict[str, str]) -> bool:
    """Можно ли исправлять: оригинал есть в статье, новое написание с ним сходится, имя осталось тем же."""
    if not RU_WORD.fullmatch(right) or right == word or not ORIG_WORD.fullmatch(original):
        return False
    o = names.norm(original)
    if not any(re.search(r"(?<!\w)" + re.escape(o) + r"(?!\w)", names.norm(t)) for t in originals.values()):
        return False
    alike = difflib.SequenceMatcher(None, _stem_ru(key_ru(word)), _stem_ru(key_ru(right))).ratio()
    return alike >= SAME and same_name(right, original) and not same_name(word, original)


def replace_word(node, word: str, right: str, skip=("source_ids", "sources", "names", "seen_before")) -> int:
    """Меняет слово целиком во всех строках, возвращает число замен."""
    pat, n = re.compile(r"(?<![\w-])" + re.escape(word) + r"(?!\w)"), 0
    for k, v in list(node.items() if isinstance(node, dict) else enumerate(node)):
        if k in skip:
            continue
        if isinstance(v, str):
            node[k], c = pat.subn(right, v)
            n += c
        elif isinstance(v, (dict, list)):
            n += replace_word(v, word, right, skip)
    return n


def run(digest: dict, blocks: list[dict], originals: dict[str, str], past: list[dict]) -> tuple[list[str], list[str]]:
    """Сверяет и исправляет сводку на месте. Возвращает (исправлено, осталось под вопросом)."""
    foreign = [f"{w} (не русские буквы)" for w in foreign_letters(digest)]
    items = suspects(digest, blocks, originals, usual_words(past),
                     ordinary_words([*past, {"digest": digest}]))
    print(f"[daily] сверка имён: не нашлось в статьях {len(items)}")
    if not items:
        return [], foreign
    in_doubt = [f"{s.word} (в статье {s.near[0][0]})" for s in items if s.near]
    try:
        res = llm.ask(llm.HAIKU, prompts.NAMES_SYSTEM, _question(items[:MAX_ASK]), llm.NameCheck,
                      effort="low", max_tokens=6000)
    except Exception as e:  # сверка не должна ломать выпуск
        print(f"[daily] сверка имён не удалась: {e}")
        return [], foreign + in_doubt
    if not res:
        return [], foreign + in_doubt
    by_word = {s.word: s for s in items[:MAX_ASK]}
    fixed, doubt = [], []
    for v in res.names:
        word, original, right = v.word.strip(), v.original.strip(), v.right.strip()
        # Haiku может вернуть имя с фамилией: берём то слово, с которым сошлось исправление
        original = next((w for w in original.split() if right and same_name(right, w)), original)
        if word not in by_word or v.verdict == "ok":
            continue
        if v.verdict == "error" and accepted(word, original, right, originals):
            replace_word(digest, word, right)
            replace_word(blocks, word, right)
            fixed.append(f"{word} -> {right} ({original})")
        else:
            doubt.append(f"{word}" + (f" (в статье {original})" if original else " (в статьях не нашлось)"))
    return fixed, foreign + list(dict.fromkeys(doubt))
