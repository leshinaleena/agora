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


class EmptyDigest(unittest.TestCase):
    """11.12.2026: модель вернула номера заметок, которых нет в списке, и в канал ушла пустая сводка."""

    def run_build(self, selections):
        from bot import feeds, llm
        items = [feeds.Item(id=f"n{k}", source=f"Издание {k}", lang="el", title=f"Заметка номер {k} о событии дня", summary="",
                            link=f"https://example.gr/{k}", published=0, text="x" * 700) for k in range(1, 31)]
        sel_iter = iter(selections)

        def ask(model, system, user, schema, *a, **kw):
            if schema is llm.Selection:
                return next(sel_iter)
            if schema is llm.Notes:
                return llm.Notes(facts=["факт"], disagreement="", dates_ahead=[], is_new=True, event_date="", old_news=False)
            return llm.Proof(fixes=[])

        digest = llm.Digest(main=[], mood=[], agenda=[], brief=[], athens=[], watch=[])
        with mock.patch.object(feeds, "collect", return_value=(items, {})), \
                mock.patch.object(llm, "ask", side_effect=ask) as asked, \
                mock.patch.object(llm, "ask_batch", return_value=digest) as wrote, \
                mock.patch.object(daily, "weather", return_value=""), \
                mock.patch.object(daily, "previous", return_value={}), \
                mock.patch.object(daily, "recent", return_value=[]):
            try:
                return daily.build(dt.date(2026, 12, 11)), asked, wrote
            except SystemExit as e:
                return e, asked, wrote

    def selection(self, ids_of):
        from bot import llm
        return llm.Selection(stories=[llm.Story(working_title=f"Сюжет {k}", rubric="politics", importance=3,
                                                item_ids=ids_of(k)) for k in range(1, 7)])

    def test_ids_without_letter_are_understood(self):
        data, _, wrote = self.run_build([self.selection(lambda k: [str(k), f"N{k + 10}"])])
        self.assertIsInstance(data, dict)
        self.assertEqual(len(data["stories"]), 6)
        wrote.assert_called_once()

    def test_bad_ids_retry_then_stop_without_publishing(self):
        bad = self.selection(lambda k: [f"n{k + 500}"])
        result, asked, wrote = self.run_build([bad, bad])
        self.assertIsInstance(result, SystemExit)
        self.assertEqual(asked.call_count, 2)  # отбор повторён один раз
        wrote.assert_not_called()  # до Sonnet и до канала дело не дошло

    def test_retry_helps(self):
        bad = self.selection(lambda k: ["n999"])
        good = self.selection(lambda k: [f"n{k}"])
        data, _, _ = self.run_build([bad, good])
        self.assertEqual(len(data["stories"]), 6)

    def test_norm_id(self):
        for raw in ["n123", "N123", "123", "#n123", " n123 ", "n0123"]:
            self.assertEqual(daily.norm_id(raw), "n123")


class Quality(unittest.TestCase):
    def test_prefilter_drops_sport_and_duplicates(self):
        from bot import feeds
        mk = lambda k, title, link="https://x.gr/a": feeds.Item(id=f"n{k}", source="S", lang="el", title=title,
                                                              summary="", link=link + str(k), published=0)
        items = [mk(1, "Μητσοτάκης στη Ρώμη για τον προϋπολογισμό της ΕΕ"),
                 mk(2, "Μητσοτακης στη ρωμη για τον προϋπολογισμο της ΕΕ!"),
                 mk(3, "Ολυμπιακός: νίκη στο Champions League"),
                 mk(4, "Κάτι άλλο", "https://www.protothema.gr/sports/"),
                 mk(5, "Απεργία ταξί στις 15 Δεκεμβρίου στην Αττική")]
        out, dropped = feeds.prefilter(items)
        self.assertEqual([i.title.split()[0] for i in out], ["Μητσοτάκης", "Απεργία"])
        self.assertEqual([i.id for i in out], ["n1", "n2"])
        self.assertEqual(dropped, {"спорт и светское": 2, "повторы": 1})

    def test_date_mismatch_found(self):
        d = {"watch": ["16 декабря (вторник): голосование по бюджету", "15 декабря, вторник: забастовка",
                       "Во вторник, 15 декабря: лидеры партий", "в субботу, 13 декабря: министры"]}
        bad = daily.date_mismatches(d, dt.date(2026, 12, 11))
        self.assertEqual(len(bad), 2, bad)
        self.assertIn("среда", bad[0])

    def test_calendar(self):
        self.assertTrue(daily.calendar(dt.date(2026, 12, 11)).startswith("пт 11 декабря, сб 12 декабря"))

    def test_kasidiaris_case_skipped(self):
        """11.12: старая поездка Касидиариса из одного издания стала главной новостью."""
        from bot import feeds, llm
        items = [feeds.Item(id=f"n{k}", source=f"Издание {k}", lang="el", title=f"Сюжет дня номер {k} подробно",
                            summary="", link=f"https://example.gr/{k}", published=0, text="x" * 700) for k in range(1, 31)]
        sel = llm.Selection(stories=[llm.Story(working_title=f"Сюжет {k}", rubric="politics", importance=5,
                                               item_ids=[f"n{k}", f"n{k + 4}"] if k > 1 else ["n1"]) for k in range(1, 5)]
                            + [llm.Story(working_title="Касидиарис в Москве", rubric="russia", importance=5,
                                         item_ids=["n8"])])

        def ask(model, system, user, schema, *a, **kw):
            if schema is llm.Selection:
                return sel
            if schema is llm.Notes:
                old = "Касидиарис" in user
                return llm.Notes(facts=["факт"], disagreement="", dates_ahead=[], is_new=True,
                                 event_date="2026-11-25" if old else "2026-12-10", old_news=old)
            return llm.Proof(fixes=[])

        digest = llm.Digest(main=[llm.MainStory(headline="Сюжет 1", lead="", details="", source_ids=["n1"])],
                            mood=[], agenda=[], brief=[], athens=[], watch=["16 декабря (вторник): голосование"])
        with mock.patch.object(feeds, "collect", return_value=(items, {"Kathimerini": "ответ 403"})), \
                mock.patch.object(llm, "ask", side_effect=ask), \
                mock.patch.object(llm, "ask_batch", return_value=digest) as wrote, \
                mock.patch.object(daily, "weather", return_value=""), \
                mock.patch.object(daily, "previous", return_value={}), \
                mock.patch.object(daily, "recent", return_value=[]):
            data = daily.build(dt.date(2026, 12, 11))
        material = wrote.call_args[0][2]
        self.assertNotIn("Касидиарис", material)
        self.assertIn("ОДИН ИСТОЧНИК", material)  # сюжет 1 — из одного издания
        self.assertIn("Календарь: пт 11 декабря", material)
        self.assertEqual(data["editor"]["main_one_source"], ["Сюжет 1"])
        self.assertEqual(len(data["editor"]["dates"]), 1)
        note = daily.editor_note(data)
        for part in ("Касидиарис", "одного издания", "Проверить даты", "Kathimerini"):
            self.assertIn(part, note)


class Volume(unittest.TestCase):
    def test_details_expandable_and_posts_fit(self):
        """Сводка 11.12, у каждого пункта подробности по 550 знаков: каждый пост в пределах Telegram, теги целы."""
        data = archived("2026-12-11")
        for sec in ["mood", "agenda", "athens"]:
            for b in data["digest"][sec]:
                b["details"] = "Подробность. " * 42
        for s in data["digest"]["brief"]:
            for b in s["bullets"]:
                b["details"] = "Подробность. " * 42
        msgs = daily.render(data)
        parts = [p for m in msgs for p in telegram.split(m)]
        self.assertIn("<blockquote expandable>Подробность.", "".join(parts))
        for p in parts:
            self.assertLessEqual(telegram.visible_len(p), 4096)
            self.assertEqual(p.count("<blockquote"), p.count("</blockquote>"))
            self.assertEqual(p.count("<a "), p.count("</a>"))

    def test_old_archive_without_details(self):
        self.assertNotIn("expandable>Подроб", "".join(daily.render(archived("2026-12-10"))))

    def test_stamps(self):
        found = daily.stamps({"main": [{"headline": "Важно отметить, что бюджет является главным",
                                        "lead": "Министр дал интервью", "details": "", "source_ids": []}]})
        self.assertEqual(len(found), 2, found)

    def test_missed_by_competitor(self):
        from bot import feeds, llm
        items = [feeds.Item(id="n7", source="Русские в Афинах (Telegram)", lang="ru", title="Забастовка такси",
                            summary="Таксисты бастуют 15 декабря", link="https://t.me/ruassianathens/1", published=0,
                            extra={"signal": True, "competitor": True})]
        res = llm.Coverage(missed=[llm.Missed(topic="Забастовка такси 15 декабря", post_ids=["n7"])])
        with mock.patch.object(llm, "ask", return_value=res) as asked:
            out = daily.missed_by_us(items, {"watch": ["Бюджет"]})
        self.assertEqual(out, ["Забастовка такси 15 декабря https://t.me/ruassianathens/1"])
        self.assertIn("Таксисты бастуют", asked.call_args[0][2])
