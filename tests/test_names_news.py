"""Словарь имён и ссылки Google News. Без Claude и без сети: python -m unittest discover tests"""
import base64
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from bot import feeds, names

ROOT = Path(__file__).resolve().parent.parent


class Dictionary(unittest.TestCase):
    def test_file_is_valid(self):
        for e in names.entries():
            self.assertTrue(e.get("ru"), e)
            self.assertIn(e.get("g"), {"м", "ж", "мн", "ср"}, e)
            self.assertIsInstance(e.get("match"), list, e)
            self.assertFalse(set(e) - {"ru", "g", "note", "forms", "match"}, e)  # лишняя запятая в YAML даёт лишний ключ

    def test_hints_from_greek_capitals(self):
        lines = names.hints("Ο ΜΗΤΣΟΤΑΚΗΣ στον Πειραιά για τη Σαλαμίνα")
        text = "\n".join(lines)
        self.assertIn("Мицотакис", text)
        self.assertIn("Мицотакиса", text)  # подсказка по падежу
        self.assertIn("Пирей", text)
        self.assertIn("Саламин", text)

    def test_female_not_declined(self):
        line = "\n".join(names.hints("Η Ζωή Κωνσταντοπούλου"))
        self.assertIn("не склоняется", line)

    def test_whole_word_only(self):
        self.assertEqual(names.hints("ευπαθείς ομάδες"), [])  # «ευπ» — разведка ΕΥΠ, только целое слово

    def test_fixes_keep_case_ending(self):
        self.assertEqual(names.fix_text("встреча с Митсотакисом")[0], "встреча с Мицотакисом")
        self.assertEqual(names.fix_text("сторонники Золотого рассвета")[0], "сторонники Золотой зари")
        self.assertEqual(names.fix_text("партия ЕЛАС и Сириза")[0], "партия ЭЛАС и СИРИЗА")
        self.assertEqual(names.fix_text("в Фалирон")[0], "в Фалиро")

    def test_correct_text_untouched(self):
        ok = "Мицотакис встретился с Эрдоганом в Пирее, в Ираклионе и на Саламине; «Новая демократия» и ПАСОК."
        self.assertEqual(names.fix_text(ok), (ok, []))

    def test_greek_case_flagged(self):
        self.assertEqual(names.warnings_in("правительство Мицотаки"), ["Мицотаки"])
        self.assertEqual(names.warnings_in("с Мицотакисом и о Мицотакисе"), [])

    def test_check_digest_skips_ids(self):
        d = {"main": [{"headline": "Митсотакис в Салониках", "source_ids": ["ЕЛАС"]}]}
        fixed, _ = names.check(d)
        self.assertEqual(d["main"][0]["headline"], "Мицотакис в Салониках")
        self.assertEqual(d["main"][0]["source_ids"], ["ЕЛАС"])
        self.assertEqual(fixed, ["Митсотакис -> Мицотакис"])

    def test_real_errors_in_archive(self):
        # 27.11 бот написал «Золотого рассвета» и «Хатзидакис» — словарь должен это найти
        d = json.loads((ROOT / "archive" / "2026-11-27.json").read_text("utf-8"))["digest"]
        fixed, _ = names.check(d)
        self.assertIn("Золотого рассвета -> Золотой зари", fixed)


class GoogleNews(unittest.TestCase):
    LINK = "https://news.google.com/rss/articles/CBMiXkFVX3lxTE5abc_DEF-123?oc=5"

    def setUp(self):
        feeds._gn["fails"] = 0

    def test_new_format(self):
        page = SimpleNamespace(status_code=200, text='<c-wiz><div jscontroller="x" data-n-a-sg="SIG" data-n-a-ts="1764500000">')
        answer = ")]}'\n\n" + json.dumps([["wrb.fr", "Fbv4je", json.dumps(["garturlres", "https://www.dailysabah.com/politics/x", 1]),
                                           None, None, None, "generic"]]) + "\n"
        sess = SimpleNamespace(get=mock.Mock(return_value=page),
                               post=mock.Mock(return_value=SimpleNamespace(status_code=200, text=answer)))
        self.assertEqual(feeds.resolve_google_news(self.LINK, sess), "https://www.dailysabah.com/politics/x")
        sent = json.loads(sess.post.call_args.kwargs["data"]["f.req"])
        self.assertIn("SIG", sent[0][0][1])  # подпись со страницы ушла в запрос

    def test_old_format(self):
        code = base64.urlsafe_b64encode(b"\x08\x13\x22\x2bhttps://www.reuters.com/world/greece-1/\xd2\x01\x00").decode().rstrip("=")
        self.assertEqual(feeds.resolve_google_news(f"https://news.google.com/rss/articles/{code}"),
                         "https://www.reuters.com/world/greece-1/")

    def test_gives_up_after_failures(self):
        bad = SimpleNamespace(get=mock.Mock(return_value=SimpleNamespace(status_code=429, text="")), post=mock.Mock())
        for _ in range(5):
            self.assertEqual(feeds.resolve_google_news(self.LINK, bad), "")
        self.assertEqual(bad.get.call_count, 3)  # после трёх отказов Google больше не дёргаем

    def test_read_article_uses_real_link(self):
        item = feeds.Item(id="n1", source="Daily Sabah", lang="en", title="t", summary="анонс", link=self.LINK,
                          published=0, via="Google News (Турция о Греции)")
        article = SimpleNamespace(status_code=200, text="<html>статья</html>")
        with mock.patch.object(feeds, "resolve_google_news", return_value="https://www.dailysabah.com/a"), \
                mock.patch.object(feeds.requests, "get", return_value=article), \
                mock.patch.object(feeds.trafilatura, "extract", return_value="Полный текст. " * 40):
            text = feeds.read_article(item)
        self.assertTrue(text.startswith("Полный текст."))
        self.assertEqual(item.link, "https://www.dailysabah.com/a")  # читатели получат ссылку на саму статью
        self.assertEqual(feeds.country_of(item), "Турция")

    def test_not_resolved_keeps_snippet(self):
        item = feeds.Item(id="n1", source="Le Monde", lang="fr", title="t", summary="анонс", link=self.LINK, published=0)
        with mock.patch.object(feeds, "resolve_google_news", return_value=""):
            self.assertEqual(feeds.read_article(item), "анонс")

    def test_greek_outlet_has_no_country(self):
        item = feeds.Item(id="n1", source="Kathimerini", lang="el", title="t", summary="", link="https://www.kathimerini.gr/x", published=0)
        self.assertEqual(feeds.country_of(item), "")


if __name__ == "__main__":
    unittest.main()
