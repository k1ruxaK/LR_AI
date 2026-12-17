"""Export the committed diary as linked Markdown notes for Obsidian."""

import json
import os
import re
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import indent

from language import MEAL_NAMES


def write(path, content):
    data = (content + "\n").encode("utf-8")
    if path.exists() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def markdown(text):
    return re.sub(r"([\\`*_\[\]<>|])", r"\\\1", text)


def source_note(row):
    metadata = (
        f"Отправитель: `{row['sender']}`  \n"
        f"Канал: `{row['channel']}`  \n"
        f"Чат и сообщение: `{row['chat']}/{row['external_id']}`  \n"
        f"Время сообщения: `{row['sent']}`"
    )
    decision = ""
    if row["decision"]:
        decision = "\n\n## Интерпретация\n\n" + indent(row["decision"], "    ")
    return f"# Сообщение {row['id']}\n\n{metadata}\n\n## Исходный текст\n\n" + indent(row["text"], "    ") + decision


def meal_note(row, sources):
    day, source = row["day"], row["source"]
    label = MEAL_NAMES.get(row["kind"], "Тип не указан")
    items = "\n".join(
        f"- {markdown(item['name'])} — {markdown(item['quantity'] or 'количество не указано')}"
        for item in json.loads(row["foods"])
    )
    links = "\n".join(f"- [Сообщение {number}](../../sources/message-{number}.md)" for number in sources)
    return (
        f"# {label} · {day}\n\n"
        f"Дата: {day}  \nВремя еды: {row['clock'] or 'не указано'}  \n"
        f"Сохранено: `{row['saved']}`  \nИдентификатор записи: `{source}`\n\n"
        f"[Профиль](../../profile.md) · [Дневник за {day}](../../days/{day}.md)\n\n"
        f"## Блюда и продукты\n\n{items}\n\n## Источники\n\n{links}"
    )


def export_notes(database, vault, owner):
    meals_by_day, answers = defaultdict(list), defaultdict(list)
    for row in database.execute("SELECT source, answer FROM clarification ORDER BY answer"):
        answers[row["source"]].append(row["answer"])
    for row in database.execute("SELECT * FROM message ORDER BY id"):
        write(vault / "sources" / f"message-{row['id']}.md", source_note(row))
    for row in database.execute("SELECT * FROM meal ORDER BY day DESC, clock IS NULL, clock, source"):
        day, source = row["day"], row["source"]
        write(vault / "events" / day / f"meal-{source}.md", meal_note(row, [source] + answers[source]))
        label = MEAL_NAMES.get(row["kind"], "Тип не указан")
        meals_by_day[day].append(f"- [{label}, {row['clock'] or 'время не указано'}](../events/{day}/meal-{source}.md)")
    for day, entries in meals_by_day.items():
        write(vault / "days" / f"{day}.md", f"# Дневник за {day}\n\n" + "\n".join(entries) + "\n\n[На главную](../index.md)")
    days = "\n".join(f"- [{day}](days/{day}.md)" for day in meals_by_day) or "Дневник пока пуст."
    write(vault / "index.md", "# Дневник питания\n\n[Учебный профиль](profile.md) · [График питания](schedule.md)"
          "\n\n## Даты с записями\n\n" + days)
    write(vault / "profile.md", f"# Профиль student\n\nУчебный пользователь: `{owner}`  \nЧасовой пояс: Europe/Moscow (UTC+3)\n\n[На главную](index.md)")
    schedule = dict(database.execute("SELECT kind, clock FROM schedule"))
    plan = "\n".join(f"- {MEAL_NAMES[kind]} — {schedule[kind]}" for kind in ("breakfast", "lunch", "dinner"))
    write(vault / "schedule.md", "# График питания\n\n" + plan + "\n\n[На главную](index.md)")
