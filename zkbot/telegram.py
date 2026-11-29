"""Minimal Telegram Bot API client (long polling, so no public server is needed)."""

from __future__ import annotations

import json
from typing import Any

import httpx


class Telegram:
    def __init__(self, token: str, *, http: httpx.Client | None = None) -> None:
        self._base = f"https://api.telegram.org/bot{token}"
        self._http = http or httpx.Client(timeout=40)

    def call(self, method: str, **params: Any) -> Any:
        payload = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v)
                   for k, v in params.items() if v is not None}
        resp = self._http.post(f"{self._base}/{method}", data=payload)
        body = resp.json()
        if not body.get("ok"):
            # "message is not modified" is harmless: the card already shows this state.
            if "message is not modified" in body.get("description", ""):
                return None
            raise RuntimeError(f"Telegram {method} failed: {body.get('description')}")
        return body["result"]

    def send(self, chat_id: int, text: str, buttons: list[list[dict]] | None = None) -> dict:
        markup = {"inline_keyboard": buttons} if buttons else None
        return self.call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                         reply_markup=markup, disable_web_page_preview=True)

    def send_menu(self, chat_id: int, text: str, keyboard: list[list[str]]) -> dict:
        """Message with a persistent reply keyboard under the input field."""
        markup = {"keyboard": [[{"text": b} for b in row] for row in keyboard],
                  "resize_keyboard": True, "is_persistent": True}
        return self.call("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
                         reply_markup=markup, disable_web_page_preview=True)

    def edit(self, chat_id: int, message_id: int, text: str, buttons: list[list[dict]] | None = None) -> None:
        markup = {"inline_keyboard": buttons or []}
        self.call("editMessageText", chat_id=chat_id, message_id=message_id, text=text,
                  parse_mode="HTML", reply_markup=markup, disable_web_page_preview=True)

    def answer_callback(self, callback_id: str, text: str | None = None) -> None:
        self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    def updates(self, offset: int | None, timeout: int = 25) -> list[dict]:
        return self.call("getUpdates", offset=offset, timeout=timeout,
                         allowed_updates=["message", "callback_query"]) or []

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        self.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])
