"""Проверки без Claude и без Telegram: python -m unittest discover tests"""
import datetime as dt
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import daily, telegram

ROOT = Path(__file__).resolve().parent.parent


def archived(day: str, rev: str = "") -> dict:
    """Сводка из архива; rev — взять версию из истории git (например, до ручной правки)."""
    if rev:
        out = subprocess.run(["git", "show", f"{rev}:archive/{day}.json"], cwd=ROOT, capture_output=True, text=True)
        if out.returncode == 0:
            return json.loads(out.stdout)
        raise unittest.SkipTest("нет истории git")
    return json.loads((ROOT / "archive" / f"{day}.json").read_text("utf-8"))


class Repeats(unittest.TestCase):
    def test_same_topic_found(self):
        self.assertTrue(daily.seen_before("Встреча Тасуласа и Эрдогана в Стамбуле",
                                          ["Тасулас встретился с Эрдоганом в Стамбуле"]))

    def test_other_topic_not_found(self):
        self.assertFalse(daily.seen_before("Бюджет 2027: пенсионеры, налоги и зарплаты",
                                           ["Тасулас встретился с Эрдоганом в Стамбуле"]))

    def test_real_repeat_30_11(self):
        # 30.11 бот поставил в «Главное» встречу Тасуласа и Эрдогана, которая была главной 29.11
        auto_30 = archived("2026-11-30", rev="6e26957")
        found = daily.repeated_main(auto_30["digest"], [archived("2026-11-29")])
        self.assertTrue(any("Тасулас" in h for h in found), found)


class GreekSideAndPosts(unittest.TestCase):
    def test_real_stories_2_12(self):
        # 2.12 в сводку попали сюжеты без греческой стороны; код должен отсечь ровно их
        d = archived("2026-12-02")
        dropped = [b["title"] for b in d["stories"]
                   if b["rubric"] in daily.GREEK_RUBRICS and not daily.greek_side(b["title"], b["facts"])]
        for word in ("Эстония", "Мавритании", "Baltic Leader", "Испания", "Аль-Байды"):
            self.assertTrue(any(word in t for t in dropped), (word, dropped))
        for word in ("Кибератаки", "F-35", "Крите", "Неархос", "Фанар"):
            self.assertFalse(any(word in t for t in dropped), (word, dropped))

    def test_manual_posts_are_known(self):
        # Ручное дополнение 1.12 (опрос Veritable Polls) бот 2.12 должен считать уже опубликованным
        extra = daily.extra_posts(dt.date(2026, 12, 2))
        self.assertTrue(any("Veritable" in t for t in extra), extra)
        self.assertFalse(any(t.startswith("Источники") or t.isupper() for t in extra))


class Proofreader(unittest.TestCase):
    def digest(self):
        return {"main": [{"headline": "Прибыла российскую корвету в Пирей", "lead": "и в и", "details": "",
                          "source_ids": []}], "watch": ["Министр и премьер"]}

    def test_short_fix_ignored(self):
        d = self.digest()
        daily.apply_fixes(d, [SimpleNamespace(wrong="и", right="й")])
        self.assertEqual(d["watch"], ["Министр и премьер"])

    def test_real_fix_applied(self):
        d = self.digest()
        done = daily.apply_fixes(d, [SimpleNamespace(wrong="российскую корвету", right="российский корвет")])
        self.assertEqual(d["main"][0]["headline"], "Прибыла российский корвет в Пирей")
        self.assertEqual(len(done), 1)

    def test_only_whole_words(self):
        d = {"watch": ["Министерство обороны"]}
        daily.apply_fixes(d, [SimpleNamespace(wrong="Мини", right="Макси")])
        self.assertEqual(d["watch"], ["Министерство обороны"])


class Publishing(unittest.TestCase):
    def test_each_post_saved_at_once(self):
        """Telegram падает на втором посте: номер первого уже в архиве, повторный запуск не публикует."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(daily, "ARCHIVE", Path(tmp)), \
                mock.patch.object(daily.time, "sleep"), mock.patch.dict(os.environ, {"REPLACE": "no"}):
            calls = []

            def send(part):
                calls.append(part)
                if len(calls) == 2:
                    raise RuntimeError("Telegram sendMessage: сбой")
                return [100 + len(calls)]

            today = dt.date(2026, 12, 1)
            with mock.patch.object(telegram, "send_html", side_effect=send):
                with self.assertRaises(RuntimeError):
                    daily.publish({"date": str(today)}, ["первое", "второе"], today)
            saved = json.loads((Path(tmp) / f"{today}.json").read_text("utf-8"))
            self.assertEqual(saved["sent_ids"], [101])


class Rendering(unittest.TestCase):
    def test_archive_fits_telegram(self):
        for f in sorted((ROOT / "archive").glob("2026-*.json")):
            data = json.loads(f.read_text("utf-8"))
            if not data.get("digest"):
                continue
            with mock.patch.object(daily.feeds, "no_link_domains", return_value=[]):
                msgs = daily.render(data)
            for m in msgs:
                self.assertLessEqual(telegram.visible_len(m), telegram.LIMIT, f.name)


if __name__ == "__main__":
    unittest.main()
