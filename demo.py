"""Reproducible sample scenario with predefined model decisions."""

from contextlib import closing
from datetime import datetime
from tempfile import TemporaryDirectory
from pathlib import Path

from diary import Diary, MOSCOW


FIRST = datetime(2026, 12, 10, 22, 30, tzinfo=MOSCOW)
SECOND = datetime(2026, 12, 11, 12, 0, tzinfo=MOSCOW)
THIRD = datetime(2026, 12, 12, 0, 5, tzinfo=MOSCOW)
BREAKFAST = "Сегодня на завтрак в 08:15 ел овсянку 180 г и яблоко."
LUNCH = "Сегодня в 13:20 на обед ел гречку и курицу."
DINNER = "Сегодня на ужин в 19:10 съел овощной салат."
SNACK = "Сегодня на перекус выпил один стакан кефира."
INCOMPLETE = "Сегодня пообедал."
PROPOSAL = "Перенеси ужин на 19:30."
DIARY = "Что я ел вчера?"
FUTURE = "Завтра поем суп."


class SampleModel:
    def classify(self, text, clarification=None):
        decisions = {
            (BREAKFAST, None): ("meal", "breakfast", [("овсянка", "180 г"), ("яблоко", None)]),
            (LUNCH, None): ("meal", "lunch", [("гречка", None), ("курица", None)]),
            (DINNER, None): ("meal", "dinner", [("овощной салат", None)]),
            (SNACK, None): ("meal", "snack", [("кефир", "один стакан")]),
            (INCOMPLETE, None): ("meal", "lunch", []),
            (INCOMPLETE, "Ел чечевичный суп."): ("meal", "lunch", [("чечевичный суп", None)]),
            (DIARY, None): ("diary", "unknown", []),
            (FUTURE, None): ("future", "unknown", []),
            (PROPOSAL, None): ("move", "dinner", []),
        }
        action, meal, foods = decisions[(text, clarification)]
        return {"action": action, "meal": meal, "foods": [
            {"name": name, "quantity": quantity} for name, quantity in foods
        ]}


def run(vault):
    print("Учебный режим. Решения модели заданы в сценарии, Telegram и Ollama не требуются.\n")
    with TemporaryDirectory() as working_dir:
        database = Path(working_dir) / "demo.sqlite3"

        def send(diary, index, sent, text):
            reply = diary.handle("demo", 1, index, 1, sent, text)
            print(f"Вы> {text}\nБот> {reply}\n")

        diary = Diary(database, vault, 1, SampleModel())
        with closing(diary.db):
            send(diary, 1, FIRST, BREAKFAST)
            send(diary, 2, FIRST, LUNCH)
            send(diary, 3, FIRST, DINNER)
            send(diary, 4, SECOND, SNACK)
            send(diary, 5, SECOND, INCOMPLETE)
            send(diary, 6, SECOND, PROPOSAL)
            send(diary, 7, SECOND, "/plan")

        print("Перезапуск приложения на той же базе.\n")
        diary = Diary(database, vault, 1, SampleModel())
        with closing(diary.db):
            send(diary, 8, THIRD, "/answer Ел чечевичный суп.")
            send(diary, 9, THIRD, DIARY)
            send(diary, 10, THIRD, "/confirm 6")
            send(diary, 11, THIRD, "/confirm 6")
            send(diary, 12, THIRD, "/plan")
            send(diary, 13, THIRD, FUTURE)
        print(f"Заметки для Obsidian: {vault}")
