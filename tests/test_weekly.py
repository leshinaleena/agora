"""Понедельничная газета: будильник, черновик в личку, бюджет. Без Claude и без сети."""
import datetime as dt
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from bot import costs, timer, weekly

ROOT = Path(__file__).resolve().parent.parent
OLD = ROOT / "archive" / "weekly-2026-12-07.json"


def at(day: int, hhmm: str, month: int = 1, year: int = 2027) -> dt.datetime:
    h, m = map(int, hhmm.split(":"))
    return dt.datetime(year, month, day, h, m, tzinfo=timer.ATHENS)


class Alarm(unittest.TestCase):
    def test_monday_paper_after_digest(self):
        when, args = timer.next_event(at(4, "08:00"))  # понедельник, 4 января
        self.assertEqual((when.day, when.hour, args[0]), (4, 9, "weekly.yml"))
        self.assertIn("publish=draft", args)

    def test_no_paper_on_other_days(self):
        when, args = timer.next_event(at(5, "08:00"))
        self.assertEqual((when.day, args[0]), (6, "daily.yml"))

    def test_no_paper_before_january(self):
        when, args = timer.next_event(at(28, "08:00", month=12, year=2026))  # понедельник
        self.assertEqual((when.day, args[0]), (29, "daily.yml"))

    def test_digest_schedule_unchanged(self):
        self.assertEqual(timer.next_event(at(4, "03:00"))[1][0], "daily.yml")
        self.assertEqual(timer.next_event(at(4, "07:00"))[1][0], "watchdog.yml")


class WeekLabel(unittest.TestCase):
    def test_across_new_year(self):
        self.assertEqual(weekly.week_label(dt.date(2026, 12, 28), dt.date(2027, 1, 3)), "28 декабря – 3 января")
        self.assertEqual(weekly.week_label(dt.date(2026, 12, 21), dt.date(2026, 12, 27)), "21–27 декабря")


class Budget(unittest.TestCase):
    def fits(self, today, spent):
        with mock.patch.object(costs, "total", return_value=spent):
            return costs.weekly_fits(today)

    def test_normal_month_fits(self):
        self.assertTrue(self.fits(dt.date(2027, 1, 4), 0.55))
        self.assertTrue(self.fits(dt.date(2027, 1, 25), 5.2))

    def test_digests_come_first(self):
        self.assertFalse(self.fits(dt.date(2027, 1, 4), 5.5))  # впереди ещё 27 сводок
        self.assertFalse(self.fits(dt.date(2027, 1, 25), 8.6))


class Draft(unittest.TestCase):
    def run_main(self, tmp, env):
        html_cls = mock.Mock()
        html_cls.return_value.write_pdf.side_effect = lambda p: Path(p).write_bytes(b"%PDF")
        with mock.patch.dict(sys.modules, {"weasyprint": types.SimpleNamespace(HTML=html_cls)}), \
                mock.patch.object(weekly, "ARCHIVE", Path(tmp)), mock.patch.object(weekly, "OUT", Path(tmp) / "out"), \
                mock.patch.object(weekly.costs, "track"), mock.patch.object(weekly.llm, "client") as claude, \
                mock.patch.object(weekly.telegram, "chat_id", return_value="CHANNEL"), \
                mock.patch.object(weekly.telegram, "_call", return_value={"message_id": 1}) as call, \
                mock.patch.dict(os.environ, {"WEEK_START": "2026-12-07", "FROM_ARCHIVE": "yes", **env}):
            try:
                weekly.main()
            finally:
                claude.assert_not_called()
        return {(c.kwargs.get("json") or c.kwargs.get("data"))["chat_id"] for c in call.call_args_list}

    def test_draft_goes_only_to_lena_and_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / OLD.name
            saved.write_text(OLD.read_text("utf-8"), "utf-8")
            env = {"PUBLISH": "draft", "ALERT_CHAT_ID": "LENA"}
            self.assertEqual(self.run_main(tmp, env), {"LENA"})
            self.assertTrue(json.loads(saved.read_text("utf-8"))["draft_sent"])
            self.assertEqual(self.run_main(tmp, env), set())  # запасной запуск молчит
            self.assertEqual(self.run_main(tmp, {"PUBLISH": "yes"}), {"CHANNEL"})  # после «да» — в канал

    def test_no_private_chat_no_sending(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / OLD.name).write_text(OLD.read_text("utf-8"), "utf-8")
            with self.assertRaises(SystemExit):
                self.run_main(tmp, {"PUBLISH": "draft", "ALERT_CHAT_ID": ""})


if __name__ == "__main__":
    unittest.main()
