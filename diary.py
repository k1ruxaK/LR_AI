"""Diary operations and the SQLite transaction for each incoming message."""

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from language import MEAL_NAMES, calendar_day, stated_time, validate
from notes import export_notes


MOSCOW = timezone(timedelta(hours=3), "Europe/Moscow")
HELP = (
    "Дневник питания\n\n"
    "• Чтобы записать приём пищи, просто напиши, что ты ел.\n"
    "  Например, «Сегодня на завтрак в 08:15 ел овсянку 180 г и яблоко».\n"
    "• /today и /yesterday — записи за день. /plan — график.\n"
    "• Перенеси ужин на 19:30 — предложение изменить график.\n"
    "• /answer <текст> — ответ на уточнение, /discard — закрыть уточнение."
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (slot INTEGER PRIMARY KEY CHECK (slot = 1), owner INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS message (
    id INTEGER PRIMARY KEY, channel TEXT NOT NULL, chat INTEGER NOT NULL,
    external_id TEXT NOT NULL, sender INTEGER NOT NULL, sent TEXT NOT NULL,
    text TEXT NOT NULL, decision TEXT, reply TEXT,
    UNIQUE (channel, chat, external_id)
);
CREATE TABLE IF NOT EXISTS meal (
    source INTEGER PRIMARY KEY REFERENCES message(id), day TEXT NOT NULL,
    clock TEXT, kind TEXT NOT NULL, foods TEXT NOT NULL, saved TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schedule (kind TEXT PRIMARY KEY, clock TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pending (slot INTEGER PRIMARY KEY CHECK (slot = 1), source INTEGER REFERENCES message(id));
CREATE TABLE IF NOT EXISTS clarification (
    answer INTEGER PRIMARY KEY REFERENCES message(id), source INTEGER NOT NULL REFERENCES message(id)
);
CREATE TABLE IF NOT EXISTS proposal (
    source INTEGER PRIMARY KEY REFERENCES message(id), kind TEXT NOT NULL,
    previous TEXT NOT NULL, target TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'confirmed', 'cancelled'))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_proposal ON proposal(state) WHERE state = 'open';
"""


class Diary:
    def __init__(self, database, vault, owner, model):
        self.vault = Path(vault)
        self.owner = owner
        self.model = model
        self.db = sqlite3.connect(database, timeout=150)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.executescript(SCHEMA)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO profile VALUES (1, ?)", (owner,))
                if self.db.execute("SELECT owner FROM profile").fetchone()[0] != owner:
                    raise ValueError("У базы другой владелец. Сохраните старую базу и используйте новую папку vault.")
                self.db.executemany("INSERT OR IGNORE INTO schedule VALUES (?, ?)", (
                    ("breakfast", "08:30"), ("lunch", "13:00"), ("dinner", "19:00"),
                ))
            self.export()
        except BaseException:
            self.db.close()
            raise

    def export(self):
        # A writer cannot change the database while its notes are being exported.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            export_notes(self.db, self.vault, self.owner)

    def handle(self, channel, chat, external_id, sender, sent, text):
        if sender != self.owner:
            return None
        if len(text) > 1500:
            return "Отправьте до 1500 символов в одном сообщении."
        local_time = sent.astimezone(MOSCOW)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT reply FROM message WHERE channel = ? AND chat = ? AND external_id = ?",
                (channel, chat, str(external_id)),
            ).fetchone()
            if row:
                reply = row["reply"]
            else:
                source = self.db.execute(
                    "INSERT INTO message(channel, chat, external_id, sender, sent, text) VALUES (?, ?, ?, ?, ?, ?)",
                    (channel, chat, str(external_id), sender, local_time.isoformat(), text),
                ).lastrowid
                reply = self.respond(source, text.strip(), local_time.date())
                self.db.execute("UPDATE message SET reply = ? WHERE id = ?", (reply, source))
        self.export()
        return reply

    def respond(self, source, text, reference):
        command, _, argument = text.partition(" ")
        command = command.casefold().split("@", 1)[0]
        argument = argument.strip()
        if command in {"/start", "/help"}:
            return HELP
        if command in {"/today", "/yesterday"}:
            return self.daily(reference - timedelta(days=int(command == "/yesterday")))
        if command == "/plan":
            return self.plan()
        if command in {"/confirm", "/cancel"}:
            return self.resolve_proposal(argument, command == "/confirm")
        if command == "/discard":
            removed = self.db.execute("DELETE FROM pending").rowcount
            return "Уточнение закрыто." if removed else "Открытых уточнений нет."
        if command == "/answer":
            pending = self.db.execute("SELECT source FROM pending").fetchone()
            if not pending or not argument:
                return "Если бот ждёт уточнение, напишите /answer и ваш ответ."
            return self.answer(pending["source"], source)
        if not text or command.startswith("/"):
            return HELP

        result = self.classify(source, text)
        action, meal_kind = result["action"], result["meal"]
        day, _ = calendar_day(text, reference)
        if action == "meal":
            if day and day > reference:
                return "Эта дата ещё не наступила. Запись можно добавить после приёма пищи."
            return self.record(source, day, stated_time(text), meal_kind, result["foods"])
        if action == "diary":
            return self.daily(day) if day else "Укажите день, например «Что я ел вчера?»."
        if action == "schedule":
            return self.plan()
        if action == "move":
            return self.propose(source, meal_kind, stated_time(text))
        if action == "future":
            return "Это план на будущее. Запись можно добавить после приёма пищи."
        if action == "multiple":
            return "Опишите каждый приём пищи отдельным сообщением, пожалуйста."
        return "Я веду дневник питания. Примеры сообщений есть в /help."

    def classify(self, source, text, clarification=None):
        result = validate(self.model.classify(text, clarification))
        self.db.execute(
            "UPDATE message SET decision = ? WHERE id = ?", (json.dumps(result, ensure_ascii=False), source),
        )
        return result

    def answer(self, original, reply):
        first = self.db.execute("SELECT text, sent FROM message WHERE id = ?", (original,)).fetchone()
        origin_day = datetime.fromisoformat(first["sent"]).date()
        day, _ = calendar_day(first["text"], origin_day)
        clock = stated_time(first["text"])
        self.db.execute("INSERT INTO clarification VALUES (?, ?)", (reply, original))
        clarifications = []
        for row in self.db.execute(
            "SELECT text, sent FROM clarification JOIN message ON answer = id WHERE source = ? ORDER BY answer",
            (original,),
        ):
            text = row["text"].strip().partition(" ")[2]
            clarifications.append(text)
            reference = datetime.fromisoformat(row["sent"]).date()
            answer_day, explicit = calendar_day(text, reference)
            if answer_day or explicit:
                day = answer_day
            clock = stated_time(text) or clock
        result = self.classify(reply, first["text"], "\n".join(clarifications))
        if result["action"] not in {"meal", "other"} or (day and day > reference):
            self.db.execute("DELETE FROM clarification WHERE answer = ?", (reply,))
            return "Уточните дату или блюдо через /answer. Чтобы закрыть запрос, отправьте /discard."
        return self.record(original, day, clock, result["meal"], result["foods"])

    def record(self, source, day, clock, meal_kind, foods):
        if not day or not foods:
            pending = self.db.execute("SELECT source FROM pending").fetchone()
            if pending and pending["source"] != source:
                return "Уже есть уточнение. Ответьте через /answer или закройте его через /discard."
            self.db.execute("INSERT OR IGNORE INTO pending VALUES (1, ?)", (source,))
            missing = "день и блюда" if not day and not foods else ("день" if not day else "блюда")
            return f"Уточните {missing} командой /answer. Например, /answer сегодня, суп."

        # A quantity is kept only when it occurs in the original message or a clarification.
        originals = self.db.execute(
            "SELECT text FROM message WHERE id = ? OR id IN (SELECT answer FROM clarification WHERE source = ?)",
            (source, source),
        ).fetchall()
        evidence = "\n".join(" ".join(row["text"].casefold().split()) for row in originals)
        for food in foods:
            quantity = food["quantity"]
            if quantity and not re.search(r"(?<!\w)" + re.escape(quantity.casefold()) + r"(?!\w)", evidence):
                food["quantity"] = None
        self.db.execute("INSERT INTO meal VALUES (?, ?, ?, ?, ?, ?)", (
            source, day.isoformat(), clock, meal_kind, json.dumps(foods, ensure_ascii=False),
            datetime.now(MOSCOW).isoformat(timespec="seconds"),
        ))
        self.db.execute("DELETE FROM pending WHERE source = ?", (source,))
        return f"Записано за {day:%d.%m.%Y}.\n" + describe(meal_kind, clock, foods)

    def daily(self, day):
        rows = self.db.execute(
            "SELECT * FROM meal WHERE day = ? ORDER BY clock IS NULL, clock, source", (day.isoformat(),),
        ).fetchall()
        heading = f"Дневник за {day:%d.%m.%Y}"
        if not rows:
            return heading + "\nЗаписей нет."
        return "\n".join([heading] + [
            "• " + describe(row["kind"], row["clock"], json.loads(row["foods"])) for row in rows
        ])

    def plan(self):
        schedule = dict(self.db.execute("SELECT kind, clock FROM schedule"))
        return "\n".join(["График питания"] + [
            f"{MEAL_NAMES[kind]} — {schedule[kind]}" for kind in ("breakfast", "lunch", "dinner")
        ])

    def propose(self, source, kind, clock):
        row = self.db.execute("SELECT clock FROM schedule WHERE kind = ?", (kind,)).fetchone()
        if not row or not clock:
            return "Укажите завтрак, обед или ужин и время в формате ЧЧ:ММ."
        active = self.db.execute("SELECT source FROM proposal WHERE state = 'open'").fetchone()
        if active:
            number = active["source"]
            return f"Сначала решите по предложению №{number}: /confirm {number} или /cancel {number}."
        if row["clock"] == clock:
            return f"{MEAL_NAMES[kind]} уже запланирован на {clock}."
        self.db.execute("INSERT INTO proposal VALUES (?, ?, ?, ?, 'open')", (source, kind, row["clock"], clock))
        return (f"Предложение №{source}\n{MEAL_NAMES[kind]} — {row['clock']} → {clock}\n"
                f"Подтвердить /confirm {source}\nОтменить /cancel {source}")

    def resolve_proposal(self, argument, confirmed):
        if not argument.isascii() or not argument.isdecimal() or len(argument) > 18:
            return "Добавьте номер предложения, например /confirm 12 или /cancel 12."
        source = int(argument)
        row = self.db.execute("SELECT * FROM proposal WHERE source = ? AND state = 'open'", (source,)).fetchone()
        if not row:
            return "Открытого предложения с таким номером нет."
        if confirmed:
            self.db.execute("UPDATE schedule SET clock = ? WHERE kind = ?", (row["target"], row["kind"]))
        self.db.execute("UPDATE proposal SET state = ? WHERE source = ?", ("confirmed" if confirmed else "cancelled", source))
        if not confirmed:
            return f"Предложение №{source} отменено."
        return f"График обновлён. {MEAL_NAMES[row['kind']]} — {row['target']}."


def describe(kind, clock, foods):
    label = MEAL_NAMES.get(kind, "Тип не указан")
    items = ", ".join(f"{item['name']} ({item['quantity'] or 'количество не указано'})" for item in foods)
    return f"{label}, {clock or 'время не указано'} — {items}."
