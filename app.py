"""Run the Telegram bot, try it in the console, or preview the sample diary."""

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from diary import Diary
from language import ModelError, Ollama


ROOT = Path(__file__).resolve().parent


def settings():
    values = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            key = key.strip()
            if separator and key and not key.startswith("#"):
                values[key] = value.strip()
    values.update(os.environ)
    return values


class TelegramError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("Укажите токен BotFather в TELEGRAM_BOT_TOKEN в файле .env.")
        self.url = "https://api.telegram.org/bot" + token + "/"

    def call(self, method, **body):
        request = Request(self.url + method, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=40) as response:
                payload = json.load(response)
            if not payload.get("ok"):
                raise TelegramError("Telegram отклонил запрос.", payload.get("error_code"))
            return payload["result"]
        except HTTPError as error:
            raise TelegramError(f"Ошибка Telegram HTTP {error.code}.", error.code) from None
        except (URLError, OSError, ValueError, KeyError):
            raise TelegramError("Telegram недоступен. Проверьте подключение к интернету.") from None

    def send(self, chat, reply):
        # 1900 code points fit under Telegram's 4096-character limit even with emoji.
        while reply:
            end = min(len(reply), 1900)
            if len(reply) > end:
                end = max(reply.rfind("\n", 0, end), 0) or end
            self.call("sendMessage", chat_id=chat, text=reply[:end])
            reply = reply[end:].lstrip("\n")


def accept_update(api, diary, update):
    message = update.get("message", {})
    sender = message.get("from", {})
    chat = message.get("chat", {})
    if chat.get("type") != "private" or sender.get("id") != diary.owner:
        return
    text = message.get("text")
    if text is None:
        api.send(chat["id"], "Я принимаю текстовые сообщения. Справка — /help.")
        return
    try:
        reply = diary.handle("telegram", chat["id"], message["message_id"], sender["id"],
                             datetime.fromtimestamp(message["date"], timezone.utc), text)
    except ModelError as error:
        reply = f"Не удалось обработать сообщение. {error} После этого отправьте сообщение повторно."
    api.send(chat["id"], reply)


def telegram_loop(api, diary):
    offset = 0
    while True:
        try:
            updates = api.call("getUpdates", offset=offset, timeout=25, allowed_updates=["message"])
            for update in updates:
                accept_update(api, diary, update)
                offset = update["update_id"] + 1
        except TelegramError as error:
            if error.status in {400, 401, 403, 404, 409}:
                raise
            print(f"{error} Повтор через 5 секунд.", file=sys.stderr, flush=True)
            time.sleep(5)


def whoami(api):
    updates = api.call("getUpdates", timeout=0, allowed_updates=["message"])
    for update in reversed(updates):
        message = update.get("message", {})
        sender = message.get("from", {})
        if (message.get("chat", {}).get("type") == "private" and sender.get("id")
                and message.get("text", "").split(maxsplit=1)[:1] == ["/start"]):
            print(f"Укажите в .env: TELEGRAM_USER_ID={sender['id']}")
            return
    raise ValueError("Откройте личный чат со своим ботом, отправьте /start и снова запустите whoami.")


def console(diary):
    print("Локальная консоль с Ollama. /help — справка, /exit — выход.")
    while True:
        try:
            text = input("Вы> ").strip()
        except EOFError:
            return
        if text == "/exit":
            return
        now = datetime.now(timezone.utc)
        try:
            print(diary.handle("console", 1, now.isoformat(), 1, now, text))
        except ModelError as error:
            print(error)


def main():
    parser = argparse.ArgumentParser(description="Дневник питания с Telegram и Obsidian")
    parser.add_argument("mode", choices=["demo", "console", "whoami", "telegram"])
    args = parser.parse_args()
    if args.mode == "demo":
        from demo import run
        run(ROOT / "demo-run")
        return

    config = settings()
    if args.mode == "whoami":
        whoami(Telegram(config.get("TELEGRAM_BOT_TOKEN", "")))
        return
    model = Ollama(config.get("OLLAMA_URL") or "http://127.0.0.1:11434", config.get("OLLAMA_MODEL") or "qwen3:4b")
    if args.mode == "console":
        vault = ROOT / "vault-console"
        vault.mkdir(exist_ok=True)
        diary = Diary(vault / ".diary.sqlite3", vault, 1, model)
        with closing(diary.db):
            console(diary)
        return

    user = config.get("TELEGRAM_USER_ID", "")
    if not re.fullmatch(r"[1-9][0-9]{0,15}", user):
        raise ValueError("Укажите числовой TELEGRAM_USER_ID в .env. Его покажет python app.py whoami.")
    api = Telegram(config.get("TELEGRAM_BOT_TOKEN", ""))
    identity = api.call("getMe")
    vault = ROOT / "vault"
    vault.mkdir(exist_ok=True)
    diary = Diary(vault / ".diary.sqlite3", vault, int(user), model)
    with closing(diary.db):
        print(f"Бот @{identity['username']} запущен. Хранилище: {vault}", flush=True)
        telegram_loop(api, diary)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nРабота завершена.")
    except (ValueError, TelegramError, OSError, sqlite3.Error) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
