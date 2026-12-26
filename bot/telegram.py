"""Отправка в Telegram через бота."""
from __future__ import annotations

import os
import re
from pathlib import Path

import requests

API = "https://api.telegram.org/bot{token}/{method}"
LIMIT = 4000  # у Telegram предел 4096 символов


def _call(method: str, **kwargs) -> dict:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    r = requests.post(API.format(token=token, method=method), timeout=60, **kwargs)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description')}")
    return data["result"]


CHAT_FILE = Path(__file__).with_name("chat_id.txt")  # числовой ID канала, если он частный
_resolved: str | None = None


def chat_id() -> str:
    """Куда публиковать. Публичный канал доступен по @agora_greece, частный только по числовому ID.
    Если адрес не находится (канал стал частным), ищем ID канала в последних событиях бота."""
    global _resolved
    if os.environ.get("TELEGRAM_CHAT"):
        return os.environ["TELEGRAM_CHAT"]
    if _resolved:
        return _resolved
    if CHAT_FILE.exists() and CHAT_FILE.read_text().strip():
        _resolved = CHAT_FILE.read_text().strip()
        return _resolved
    try:
        _call("getChat", json={"chat_id": "@agora_greece"})
        _resolved = "@agora_greece"
        return _resolved
    except Exception as e:  # noqa: BLE001
        print(f"[telegram] @agora_greece недоступен ({e}), ищу ID канала")
    found = {}
    for u in _call("getUpdates", json={"limit": 100, "allowed_updates": ["channel_post", "my_chat_member", "edited_channel_post"]}):
        for key in ("channel_post", "edited_channel_post", "my_chat_member"):
            chat = (u.get(key) or {}).get("chat") or {}
            if chat.get("type") == "channel":
                found[str(chat["id"])] = chat.get("title", "")
    print(f"[telegram] найденные каналы: {found}")
    pick = [cid for cid, title in found.items() if "агора" in title.lower() or "agora" in title.lower()] or list(found)
    if len(pick) != 1:
        raise RuntimeError(f"Не удалось однозначно найти канал: {found}")
    _resolved = pick[0]
    print(f"[telegram] публикую в канал {_resolved} ({found[_resolved]})")
    return _resolved


def visible_len(text: str) -> int:
    """Длина так, как её считает Telegram: без HTML-тегов и адресов ссылок."""
    return len(re.sub(r"<[^>]+>", "", text).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))


def split(text: str) -> list[str]:
    """Делит длинный текст по пустым строкам, чтобы не порвать ссылку."""
    parts, cur = [], ""
    blocks = []
    for block in text.split("\n\n"):  # слишком длинный кусок без пустых строк делим по строкам
        blocks += block.split("\n") if visible_len(block) > LIMIT else [block]
    for block in blocks:
        if cur and visible_len(cur) + visible_len(block) + 2 > LIMIT:
            parts.append(cur)
            cur = block
        else:
            cur = f"{cur}\n\n{block}" if cur else block
    if cur:
        parts.append(cur)
    return parts


def delete(message_ids: list[int]) -> None:
    """Удалить свои прошлые сообщения в канале (Telegram разрешает в течение 48 часов)."""
    for mid in message_ids:
        try:
            _call("deleteMessage", json={"chat_id": chat_id(), "message_id": mid})
        except RuntimeError as e:
            print(f"[telegram] не удалось удалить {mid}: {e}")


def send_html(text: str, chat: str | None = None) -> list[int]:
    """В канал, а если указан chat — только туда."""
    ids = []
    for part in split(text):
        res = _call(
            "sendMessage",
            json={
                "chat_id": chat or chat_id(),
                "text": part,
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            },
        )
        ids.append(res["message_id"])
    return ids


def edit_html(message_ids: list[int], text: str) -> None:
    """Заменить текст уже опубликованных сообщений (те же части, в том же порядке)."""
    parts = split(text)
    if len(parts) != len(message_ids):
        raise RuntimeError(f"частей {len(parts)}, а сообщений {len(message_ids)}: правка невозможна")
    for mid, part in zip(message_ids, parts):
        try:
            _call("editMessageText", json={
                "chat_id": chat_id(), "message_id": mid, "text": part,
                "parse_mode": "HTML", "link_preview_options": {"is_disabled": True},
            })
            print(f"[telegram] сообщение {mid} исправлено")
        except RuntimeError as e:
            if "not modified" not in str(e):
                raise
            print(f"[telegram] сообщение {mid} без изменений")


def send_pdf(path: Path, caption_html: str, chat: str | None = None) -> None:
    with path.open("rb") as f:
        _call(
            "sendDocument",
            data={"chat_id": chat or chat_id(), "caption": caption_html, "parse_mode": "HTML"},
            files={"document": (path.name, f, "application/pdf")},
        )
