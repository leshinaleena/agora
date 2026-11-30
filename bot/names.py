"""Словарь имён (names.yaml): подсказки модели и проверка готового текста без Claude."""
from __future__ import annotations

import functools
import re
import unicodedata
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SECTIONS = ("people", "parties", "bodies", "places")
MALE_ENDINGS = ("ис", "ас", "ос", "ес")


def norm(text: str) -> str:
    """Без ударений, строчными, σ вместо ς — чтобы «ΜΗΤΣΟΤΑΚΗΣ» и «Μητσοτάκη» совпадали."""
    text = unicodedata.normalize("NFD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.lower().replace("ς", "σ")


@functools.lru_cache(maxsize=1)
def _data() -> dict:
    return yaml.safe_load((ROOT / "names.yaml").read_text("utf-8")) or {}


def entries() -> list[dict]:
    return [e for sec in SECTIONS for e in (_data().get(sec) or [])]


def _surname(e: dict) -> str:
    return e["ru"].split()[-1].strip("«»()")


def forms(e: dict) -> str:
    """Подсказка по падежам: «Мицотакиса, Мицотакису, Мицотакисом» или «не склоняется»."""
    if e.get("forms"):
        return str(e["forms"])
    if e.get("g") == "ж" and e in (_data().get("people") or []):
        return "не склоняется"
    if e.get("g") == "м" and e in (_data().get("people") or []):
        s = _surname(e)
        return f"{s}а, {s}у, {s}ом"
    return ""


def hint_line(e: dict) -> str:
    parts = [p for p in (e.get("note"), forms(e)) if p]
    gender = {"м": "м. р.", "ж": "ж. р.", "мн": "мн. ч.", "ср": "ср. р."}.get(e.get("g", ""), "")
    if e in (_data().get("people") or []) and gender:
        parts.insert(0, gender)
    return e["ru"] + (" — " + "; ".join(parts) if parts else "")


def _found(term: str, text: str) -> bool:
    term = norm(term)
    if term.endswith("!"):
        return re.search(r"(?<!\w)" + re.escape(term[:-1]) + r"(?!\w)", text) is not None
    return re.search(r"(?<!\w)" + re.escape(term), text) is not None


def hints(text: str) -> list[str]:
    """Строки словаря для имён и мест, которые встречаются в греческих или иностранных текстах."""
    t = norm(text)
    return [hint_line(e) for e in entries() if any(_found(m, t) for m in e.get("match") or [])]


def hints_block(lines) -> str:
    lines = list(dict.fromkeys(lines))
    if not lines:
        return ""
    return ("Как писать имена и названия по-русски (словарь «Агоры», следуй ему, склоняй по подсказке):\n"
            + "\n".join(f"- {x}" for x in lines))


# ---------- Проверка готового текста ----------

@functools.lru_cache(maxsize=1)
def _fix_rules() -> list[tuple[re.Pattern, str, str]]:
    rules = []
    for wrong, right in _data().get("fixes") or []:
        wrong, right = str(wrong), str(right)
        if wrong.endswith("!"):
            pat = re.compile(r"(?<![\w-])" + re.escape(wrong[:-1]) + r"(?!\w)")
        else:
            pat = re.compile(r"(?<![\w-])" + re.escape(wrong) + r"(\w*)")
        rules.append((pat, wrong.rstrip("!"), right))
    return rules


def fix_text(text: str) -> tuple[str, list[str]]:
    """Исправляет явные ошибки из раздела fixes; окончание слова (падеж) сохраняется."""
    done = []
    for pat, wrong, right in _fix_rules():
        def repl(m, wrong=wrong, right=right):
            word = m.group(0)
            new = right + (m.group(1) if m.groups() else "")
            if word == new or (m.groups() and word.startswith(right)):  # уже верно
                return word
            done.append(f"{word} -> {new}")
            return new
        text = pat.sub(repl, text)
    return text, done


@functools.lru_cache(maxsize=1)
def _male_stems() -> list[tuple[str, set[str]]]:
    """Мужские фамилии на -ис/-ас/-ос: основа и допустимые окончания (Мицотакис, -иса, -ису, -исом, -исе)."""
    out = []
    for e in _data().get("people") or []:
        s = _surname(e)
        if e.get("g") == "м" and s.endswith(MALE_ENDINGS) and len(s) >= 6:
            end = s[-2:]
            out.append((s[:-2], {end, end + "а", end + "у", end + "ом", end + "е"}))
    return out


def warnings_in(text: str) -> list[str]:
    """Подозрительные формы: греческий падеж вместо русского («правительство Мицотаки»).
    Не исправляем сами (это может быть женская фамилия родственницы), только отмечаем в архиве."""
    out = []
    for stem, ok in _male_stems():
        for m in re.finditer(r"(?<![\w-])" + re.escape(stem) + r"(\w*)", text):
            if m.group(1) not in ok:
                out.append(m.group(0))
    return out


def check(obj, skip=("source_ids",)) -> tuple[list[str], list[str]]:
    """Проверяет все строки сводки на месте: исправляет явные ошибки, собирает подозрительные формы."""
    fixed, warn = [], []

    def walk(node):
        items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else []
        for k, v in list(items):
            if k in skip:
                continue
            if isinstance(v, str):
                new, done = fix_text(v)
                fixed.extend(done)
                warn.extend(warnings_in(new))
                node[k] = new
            else:
                walk(v)

    walk(obj)
    return fixed, list(dict.fromkeys(warn))
