import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

from bot import alert, daily


class UsageLimit(unittest.TestCase):
    def test_reason_is_clear(self):
        """14.12.2026: сводка встала из-за месячного лимита, а в сообщении была сырая ошибка."""
        with tempfile.NamedTemporaryFile("w", suffix=".log", encoding="utf-8") as f:
            f.write("anthropic.BadRequestError: 400 You have reached your specified API usage limits.")
            f.flush()
            with mock.patch.dict(os.environ, {"ALERT_CHAT_ID": "1"}), \
                    mock.patch.object(alert.telegram, "_call") as call:
                alert.fail("сводка", f.name)
        self.assertIn("месячный лимит", call.call_args.kwargs["json"]["text"])


class NewYear(unittest.TestCase):
    def check(self, text, today):
        return daily.date_mismatches({"main": [{"headline": text}]}, today)

    def test_december_date_seen_in_january(self):
        self.assertEqual(self.check("среда, 30 декабря", dt.date(2027, 1, 4)), [])
        self.assertTrue(self.check("четверг, 30 декабря", dt.date(2027, 1, 4)))

    def test_january_date_seen_in_december(self):
        self.assertEqual(self.check("понедельник, 4 января", dt.date(2026, 12, 24)), [])


if __name__ == "__main__":
    unittest.main()
