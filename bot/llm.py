"""Обращения к Claude: Haiku отбирает и читает, Sonnet пишет."""
from __future__ import annotations

import os
import time
from typing import Literal, TypeVar

import anthropic
from pydantic import BaseModel

HAIKU = os.environ.get("AGORA_HAIKU", "claude-haiku-5-5")
SONNET = os.environ.get("AGORA_SONNET", "claude-sonnet-5-5")
SONNET_FALLBACK = "claude-sonnet-5"

# Цены за 1 млн токенов (ввод, вывод), долл. Нужны только для отчёта о расходе.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
}

# У Haiku 5.5 запрос длиннее 100 тыс. токенов (весь ввод, включая кэш) целиком стоит в 5 раз дороже.
LONG_PROMPT = {"claude-haiku-5-5": (100_000, 5)}

T = TypeVar("T", bound=BaseModel)
_client: anthropic.Anthropic | None = None
spent = {"usd": 0.0, "calls": 0}


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(max_retries=4)
    return _client


def _account(model: str, usage) -> None:
    pin, pout = PRICES.get(model, (2.0, 10.0))
    cache_w = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_r = getattr(usage, "cache_read_input_tokens", 0) or 0
    limit, times = LONG_PROMPT.get(model, (0, 1))
    if limit and usage.input_tokens + cache_w + cache_r > limit:
        pin, pout = pin * times, pout * times
    cost = (
        usage.input_tokens * pin + cache_w * pin * 1.25 + cache_r * pin * 0.1 + usage.output_tokens * pout
    ) / 1e6
    spent["usd"] += cost
    spent["calls"] += 1


def ask(
    model: str,
    system: str,
    user: str,
    schema: type[T],
    effort: Literal["low", "medium", "high"] = "medium",
    max_tokens: int = 16000,
    strict: bool = True,
) -> T | None:
    """Один запрос со структурированным ответом. None — если модель отказалась.
    strict=False — для больших схем (выпуск недели): схема идёт в задание, ответ проверяется после."""
    import json
    models = [model] + ([SONNET_FALLBACK] if model == SONNET else [])
    if not strict:
        system = system + ("\n\nОтветь одним JSON-объектом строго по этой схеме, без пояснений и без ```:\n"
                           + json.dumps(schema.model_json_schema(), ensure_ascii=False))
    for m in models:
        kw = {"output_format": schema} if strict else {}
        with client().messages.stream(
            model=m,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort},
            **kw,
        ) as stream:
            resp = stream.get_final_message()
        _account(m, resp.usage)
        print(f"[llm] {m}: ввод {resp.usage.input_tokens}, вывод {resp.usage.output_tokens}, "
              f"итого ${spent['usd']:.4f}", flush=True)
        if resp.stop_reason == "refusal":
            print(f"[llm] {m} отказался отвечать, пробую запасную модель")
            continue
        if resp.stop_reason == "max_tokens":
            print(f"[llm] {m}: ответ обрезан по max_tokens")
            return None
        if strict:
            return resp.parsed_output
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        text = text[text.find("{"): text.rfind("}") + 1]
        return schema.model_validate_json(text)
    return None


def ask_batch(
    model: str,
    system: str,
    user: str,
    schema: type[T],
    effort: Literal["low", "medium", "high"] = "medium",
    max_tokens: int = 16000,
    deadline: float | None = None,
) -> T | None:
    """То же, что ask, но через пакетную обработку: вдвое дешевле, ответ приходит с задержкой.
    Если к сроку deadline (unix-время) ответа нет — отменяет пакет и спрашивает обычным способом."""
    deadline = deadline or time.time() + 25 * 60
    try:
        batch = client().messages.batches.create(requests=[{
            "custom_id": "agora",
            "params": {
                "model": model,
                "max_tokens": max_tokens,
                "system": [{"type": "text", "text": system}],
                "messages": [{"role": "user", "content": user}],
                "output_config": {
                    "effort": effort,
                    "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
                },
            },
        }])
    except anthropic.APIError as e:
        print(f"[llm] пакет не создан ({e}), спрашиваю обычным способом")
        return ask(model, system, user, schema, effort, max_tokens)
    print(f"[llm] пакет {batch.id} отправлен", flush=True)
    while time.time() < deadline:
        time.sleep(20)
        batch = client().messages.batches.retrieve(batch.id)
        if batch.processing_status == "ended":
            break
    else:
        print("[llm] пакет не успел к сроку, отменяю и спрашиваю обычным способом", flush=True)
        try:
            client().messages.batches.cancel(batch.id)
        except anthropic.APIError:
            pass
        return ask(model, system, user, schema, effort, max_tokens)
    for res in client().messages.batches.results(batch.id):
        if res.result.type != "succeeded":
            print(f"[llm] пакет: {res.result.type}, спрашиваю обычным способом")
            return ask(model, system, user, schema, effort, max_tokens)
        msg = res.result.message
        pin, pout = PRICES.get(model, (2.0, 10.0))
        spent["usd"] += (msg.usage.input_tokens * pin + msg.usage.output_tokens * pout) / 2e6  # скидка 50%
        spent["calls"] += 1
        print(f"[llm] {model} (пакет): ввод {msg.usage.input_tokens}, вывод {msg.usage.output_tokens}, "
              f"итого ${spent['usd']:.4f}", flush=True)
        if msg.stop_reason != "end_turn":
            print(f"[llm] пакет: stop_reason={msg.stop_reason}, спрашиваю обычным способом")
            return ask(model, system, user, schema, effort, max_tokens)
        text = "".join(b.text for b in msg.content if b.type == "text")
        return schema.model_validate_json(text)
    return None


def research(system: str, user: str, max_searches: int = 8, model: str = SONNET) -> str:
    """Sonnet ищет в интернете (веб-поиск Claude) и возвращает заметки текстом.
    Поиск стоит $10 за 1000 запросов, то есть 1 цент за поиск, плюс токены найденных страниц."""
    messages = [{"role": "user", "content": user}]
    text = ""
    for _ in range(4):  # pause_turn: сервер просит продолжить длинный поиск
        with client().messages.stream(
            model=model,
            max_tokens=16000,
            system=system,
            messages=messages,
            output_config={"effort": "medium"},
            tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": max_searches}],
        ) as stream:
            resp = stream.get_final_message()
        _account(model, resp.usage)
        n = getattr(getattr(resp.usage, "server_tool_use", None), "web_search_requests", 0) or 0
        spent["usd"] += n * 0.01
        print(f"[llm] поиск: {n} запросов, итого ${spent['usd']:.4f}", flush=True)
        text += "".join(b.text for b in resp.content if b.type == "text")
        if resp.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": resp.content}]
    return text


# ---------- Схемы ответов ----------

Rubric = Literal[
    "politics", "neighbors", "eu_world", "migration", "security", "economy", "society", "mood", "russia", "athens"
]


class Story(BaseModel):
    working_title: str  # рабочее название сюжета по-русски
    rubric: Rubric
    importance: int  # 1–5
    item_ids: list[str]  # номера заметок из списка, лучшие первыми


class Selection(BaseModel):
    stories: list[Story]


class Notes(BaseModel):
    facts: list[str]  # факты, цифры, цитаты по-русски, каждый со ссылкой на издание в скобках
    disagreement: str  # чем расходятся издания, если расходятся; иначе пустая строка
    dates_ahead: list[str]  # будущие даты и события из текстов: «25 ноября: забастовка ADEDY»
    is_new: bool  # есть ли в сюжете новое по сравнению со вчерашней сводкой
    event_date: str  # когда случилось главное событие сюжета, ГГГГ-ММ-ДД; пусто, если из текстов не ясно
    old_news: bool  # статьи лишь пересказывают событие старше двух суток, нового за сутки нет


class MainStory(BaseModel):
    headline: str
    lead: str  # 1–2 предложения: суть
    details: str  # подробности, 4–8 предложений, уходят под «ещё»
    source_ids: list[str]


class Bullet(BaseModel):
    label: str  # короткая жирная метка: «Опросы», «Кабель GSI»; может быть пустой
    text: str
    details: str  # подробности под «ещё» (2–4 предложения); пусто, если добавить нечего
    source_ids: list[str]


class BriefSection(BaseModel):
    title: Literal[
        "Политика", "Турция, Кипр и соседи", "Европа и мир", "Миграция", "Безопасность и море",
        "Экономика", "Общество", "Россия и Греция, русские в Греции",
    ]
    bullets: list[Bullet]


class Digest(BaseModel):
    main: list[MainStory]  # ровно 3 главные истории
    mood: list[Bullet]  # улица, забастовки, цены, опросы
    agenda: list[Bullet]  # что происходит сегодня
    brief: list[BriefSection]
    athens: list[Bullet]  # практическое для живущих в Афинах: транспорт, забастовки, город
    watch: list[str]  # «19 ноября: …» — за чем следим в ближайшие дни


class Missed(BaseModel):
    topic: str  # о чём был пост конкурента, по-русски, коротко
    post_ids: list[str]  # номера постов конкурента


class Coverage(BaseModel):
    missed: list[Missed]  # темы конкурента, которых нет в нашей сводке


class Fix(BaseModel):
    wrong: str  # точный кусок с ошибкой
    right: str  # он же исправленный


class Proof(BaseModel):
    fixes: list[Fix]


class NameVerdict(BaseModel):
    word: str  # имя из сводки, как в списке
    verdict: Literal["ok", "error", "unknown"]
    original: str  # слово из статьи, с которым сверили; пусто, если его нет
    right: str  # верное написание в том же падеже; пусто, если ошибки нет


class NameCheck(BaseModel):
    names: list[NameVerdict]
