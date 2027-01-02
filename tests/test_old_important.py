import datetime as dt
import unittest

from bot import daily, names


class OldImportant(unittest.TestCase):
    def test_important_story_waits_longer(self):
        """30.12: закон о гражданстве от 23.12 нельзя было отбрасывать как старый."""
        today = dt.date(2026, 12, 30)
        self.assertTrue(daily.too_old("2026-12-23", today))
        self.assertFalse(daily.too_old("2026-12-23", today, daily.OLD_DAYS_IMPORTANT))
        self.assertTrue(daily.too_old("2026-12-01", today, daily.OLD_DAYS_IMPORTANT))

    def test_past_name_mistakes_are_fixed(self):
        text, _ = names.fix_text("По данным ЭОДУ, EODY и ОАЗП: Сирижос, Кыранакис и Узар Инджирли.")
        self.assertEqual(text, "По данным ЭОДИ, ЭОДИ и ОАСП: Сиригос, Киранакис и Усар Инджирли.")
