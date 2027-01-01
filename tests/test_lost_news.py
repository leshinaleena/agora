"""26.12.2026: сводка потеряла Snappi, россиян в тюрьмах и Дендиаса и оставила «65 спасённых» вместо 69."""
import datetime as dt
import unittest
from unittest import mock

from bot import daily, feeds, llm

TODAY = dt.date(2026, 12, 26)


def item(k, title, hour=12, via=""):
    return feeds.Item(id=f"n{k}", source=f"Издание {k}", lang="el", title=title, summary="",
                      link=f"https://example.gr/{k}", published=hour * 3600, text="x" * 700, via=via)


class Repeat(unittest.TestCase):
    def test_country_names_are_not_enough(self):
        self.assertEqual(daily.seen_before("Дендиас с Коса: «Греция никому не угрожает», протянутая рука Турции",
                                           ["Турция и Греция: S-400, Ирак и F-35"]), "")


class Update(unittest.TestCase):
    early = item(1, "Νέο προσφυγικό ναυάγιο ανοιχτά της Ιεράπετρας: Ένας νεκρός και 65 διασωθέντες", 14)

    def test_later_figures_added(self):
        late = item(2, "Ιεράπετρα: Πέντε ημέρες στη θάλασσα, ένας νεκρός και 69 εξαντλημένοι διασωθέντες", 19)
        other = item(3, "Κυβερνοεπίθεση στη Snappi: Διέρρευσαν τα δεδομένα πελατών", 22)
        self.assertIs(daily.later_update([self.early], [self.early, late, other]), late)

    def test_nothing_newer(self):
        self.assertIsNone(daily.later_update([self.early], [self.early]))


class Doubtful(unittest.TestCase):
    def build(self, event_date, writer_takes):
        items = [item(k, f"Θέμα{k} άλλο{k} νέο{k}") for k in range(1, 31)]
        stories = [llm.Story(working_title=f"Событие{k} номер{k}", rubric="economy", importance=4,
                             item_ids=[f"n{k}"]) for k in range(1, 5)]
        stories.append(llm.Story(working_title="Утечка в банке Snappi", rubric="economy", importance=4,
                                 item_ids=["n9"]))

        def ask(model, system, user, schema, *a, **kw):
            if schema is llm.Selection:
                return llm.Selection(stories=stories)
            if schema is llm.Notes:
                old = "Snappi" in user
                return llm.Notes(facts=["факт"], disagreement="", dates_ahead=[], is_new=not old,
                                 event_date=event_date if old else "2026-12-25", old_news=old)
            return llm.Proof(fixes=[])

        bullet = llm.Bullet(label="Банки", text="Утечка", details="", source_ids=["n9"])
        brief = [llm.BriefSection(title="Экономика", bullets=[bullet])] if writer_takes else []
        digest = llm.Digest(main=[], mood=[], agenda=[], brief=brief, athens=[], watch=[])
        with mock.patch.object(feeds, "collect", return_value=(items, {})), \
                mock.patch.object(llm, "ask", side_effect=ask), \
                mock.patch.object(llm, "ask_batch", return_value=digest) as wrote, \
                mock.patch.object(daily, "weather", return_value=""), \
                mock.patch.object(daily, "previous", return_value={}), \
                mock.patch.object(daily, "recent", return_value=[]):
            return daily.build(TODAY), wrote.call_args[0][2]

    def test_unknown_date_goes_to_writer(self):
        data, material = self.build("", writer_takes=True)
        self.assertIn("ПОД ВОПРОСОМ", material)
        self.assertIn("Утечка в банке Snappi", [s["title"] for s in data["stories"]])

    def test_writer_may_refuse(self):
        data, _ = self.build("2026-12-21", writer_takes=False)
        self.assertNotIn("Утечка в банке Snappi", [s["title"] for s in data["stories"]])
        self.assertTrue(any("Snappi" in s for s in data["editor"]["skipped"]))

    def test_really_old_still_skipped(self):
        _, material = self.build("2026-12-01", writer_takes=False)
        self.assertNotIn("Snappi", material)


if __name__ == "__main__":
    unittest.main()
