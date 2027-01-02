"""Сверка имён с оригиналом. Без Claude и без сети: ответ Haiku подставлен."""
import unittest
from unittest import mock

from bot import daily, llm, namecheck as nc

ORIGINALS = {
    "n1": "Αφέθηκε ελεύθερος ο Γρηγόρης Σταματόπουλος\nΗ κατάθεση Σταματόπουλου στο δικαστήριο.",
    "n2": "Φαραντούρης για υποκλοπές: «Οι τεχνολογικοί κολοσσοί»\nΟ ευρωβουλευτής Νικόλαος Φαραντούρης μίλησε.",
    "n3": "Φωτιά σε αποθήκη στη Σταμάτα",
}
BLOCKS = [{"title": f"сюжет {i}", "sources": [{"id": i}], "facts": []} for i in ORIGINALS]


def digest():
    return {
        "main": [{"headline": "Суд отпустил Григориса Стаменопулоса", "lead": "Стаменопулос молчал.", "details": "",
                  "source_ids": ["n1"]}],
        "brief": [{"title": "Политика", "bullets": [
            {"label": "Прослушка", "text": "Депутат Николаос Фаранторис потребовал мер.", "details": "", "source_ids": ["n2"]}]}],
        "watch": [],
    }


def answer(*rows):
    return llm.NameCheck(names=[llm.NameVerdict(word=w, verdict=v, original=o, right=r) for w, v, o, r in rows])


class SameName(unittest.TestCase):
    def test_right_spellings(self):
        for ru, el in [
            ("Димитриадисом", "Δημητριάδη"), ("Геровасили", "Γεροβασίλη"), ("Майоркинис", "Μαγιορκίνης"),
            ("Йоргоса", "Γιώργος"), ("Яннис", "ΓΙΑΝΝΗΣ"), ("Аспропиргосе", "Ασπρόπυργο"), ("Айзенкот", "Άιζενκοτ"),
            ("Цукалас", "Τσουκαλάς"), ("Дендиаса", "Δένδια"), ("Андрулакис", "Ανδρουλάκης"), ("Стурнарас", "Στουρνάρας"),
            ("Буфидиса", "Μπουφίδη"), ("Касселакис", "Κασσελάκης"), ("Эвангелос", "Ευάγγελος"), ("Димитриадис", "Dimitriadis"),
            ("Трампа", "Τραμπ"), ("Хафтара", "Χαφτάρ"), ("Мандре", "Μάνδρα"), ("Элефсины", "Ελευσίνα"),
        ]:
            self.assertTrue(nc.same_name(ru, el), (ru, el))

    def test_december_errors(self):
        # настоящие ошибки из сводок 17, 18, 24 и 25 декабря
        for ru, el in [
            ("Дименидис", "Δημητριάδης"), ("Герогиавасили", "Γεροβασίλη"), ("Магиоркинис", "Μαγιορκίνης"),
            ("Асприпиргосе", "Ασπρόπυργο"), ("Эйзенкот", "Άιζενκοτ"), ("Бухидис", "Μπουφίδης"),
            ("Фаранторис", "Φαραντούρης"), ("Сталмате", "Σταμάτα"), ("Дименидис", "Dimitriadis"),
        ]:
            self.assertFalse(nc.same_name(ru, el), (ru, el))


class Run(unittest.TestCase):
    def run_with(self, reply):
        d = digest()
        with mock.patch.object(nc.llm, "ask", side_effect=reply if isinstance(reply, Exception) else None,
                               return_value=reply) as ask:
            out = nc.run(d, BLOCKS, ORIGINALS, [])
        return d, out, ask

    def test_finds_only_wrong_names(self):
        words = {s.word: [w for w, _ in s.near] for s in nc.suspects(digest(), BLOCKS, ORIGINALS)}
        self.assertEqual(set(words), {"Стаменопулоса", "Стаменопулос", "Фаранторис"})
        self.assertIn("Φαραντούρης", words["Фаранторис"])

    def test_fixes_everywhere(self):
        d, (fixed, doubt), ask = self.run_with(answer(
            ("Стаменопулоса", "error", "Γρηγόρης Σταματόπουλος", "Стаматопулоса"),
            ("Стаменопулос", "error", "Σταματόπουλος", "Стаматопулос"),
            ("Фаранторис", "error", "Φαραντούρης", "Фарандурис")))
        self.assertEqual(d["main"][0]["headline"], "Суд отпустил Григориса Стаматопулоса")
        self.assertEqual(d["main"][0]["lead"], "Стаматопулос молчал.")
        self.assertIn("Фарандурис", d["brief"][0]["bullets"][0]["text"])
        self.assertEqual((len(fixed), doubt, ask.call_count), (3, [], 1))

    def test_model_is_not_trusted(self):
        d, (fixed, doubt), _ = self.run_with(answer(
            ("Стаменопулоса", "error", "Παπαδόπουλος", "Пападопулоса"),  # такого слова в статье нет
            ("Стаменопулос", "error", "Σταματόπουλος", "Стамотупулос"),  # новое написание не сходится с оригиналом
            ("Фаранторис", "error", "Σταματόπουλος", "Стаматопулос")))  # другой человек
        self.assertEqual(d, digest())
        self.assertEqual(fixed, [])
        self.assertEqual(len(doubt), 3)

    def test_failure_does_not_break_release(self):
        d, (fixed, doubt), _ = self.run_with(RuntimeError("лимит"))
        self.assertEqual((d, fixed), (digest(), []))
        self.assertTrue(any("Фаранторис" in w for w in doubt))

    def test_no_request_when_all_match(self):
        d = {"main": [{"headline": "Фарандурис выступил", "lead": "", "details": "", "source_ids": ["n2"]}]}
        with mock.patch.object(nc.llm, "ask") as ask:
            self.assertEqual(nc.run(d, BLOCKS, ORIGINALS, []), ([], []))
        ask.assert_not_called()

    def test_foreign_letters(self):
        self.assertEqual(nc.foreign_letters({"watch": ["Газета δεδομένο и Ta Nea, Hürriyet"]}), ["δεδομένο"])

    def test_editor_note(self):
        note = daily.editor_note({"date": "2026-12-26", "names_original": {"fixed": ["А -> Б (Β)"], "doubt": ["Кессес"]}})
        self.assertIn("не сошлись с оригиналом: Кессес", note)
        self.assertIn("исправлены по оригиналу: А -> Б", note)


if __name__ == "__main__":
    unittest.main()
