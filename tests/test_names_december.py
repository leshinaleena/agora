"""25.12.2026: в сводках 24 и 25 декабря были неверные фамилии."""
import unittest

from bot import names


class December(unittest.TestCase):
    def test_fixes_keep_case(self):
        text = "Дименидиса отпустили, Герогиавасили и Магиоркинис; пожар в Асприпиргосе"
        self.assertEqual(names.fix_text(text)[0],
                         "Димитриадиса отпустили, Геровасили и Майоркинис; пожар в Аспропиргосе")

    def test_hints_from_greek(self):
        h = "\n".join(names.hints("Αφέθηκε ο Γρηγόρης Δημητριάδης, Όλγα Γεροβασίλη, φωτιά στον Ασπρόπυργο, το Μαξίμου"))
        for word in ("Димитриадис", "Геровасили", "Аспропиргос", "канцелярия премьера"):
            self.assertIn(word, h)


if __name__ == "__main__":
    unittest.main()
