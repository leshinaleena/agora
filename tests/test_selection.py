"""Отбор частями: запрос к Haiku не должен переходить порог, за которым он стоит в 5 раз дороже."""
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from bot import daily, feeds, llm


def note(k):
    return feeds.Item(id=f"n{k}", source=f"Издание {k % 7}", lang="el", title=f"Заметка {k} " + "о событии " * 10,
                      summary="анонс " * 30, link=f"https://example.gr/{k}", published=0, text="")


def story(ids):
    return llm.Story(working_title="Сюжет", rubric="politics", importance=3, item_ids=ids)


class Parts(unittest.TestCase):
    def run_select(self, count, empty_first=False):
        items, asked = [note(k) for k in range(1, count + 1)], []

        def ask(model, system, user, schema, **kw):
            asked.append(user)
            if empty_first and len(asked) == 1:
                return llm.Selection(stories=[])
            ids = re.findall(r"^(n\d+) \|", user, re.M)
            return llm.Selection(stories=[story([i]) for i in ids[:20]])

        with mock.patch.object(llm, "ask", side_effect=ask):
            return daily.select_stories(items, 0, "(нет)"), asked

    def test_short_list_one_request(self):
        self.assertEqual(len(self.run_select(30)[1]), 1)

    def test_long_list_in_parts(self):
        stories, asked = self.run_select(3300)
        self.assertGreater(len(asked), 2)
        for user in asked:
            self.assertLess(len(user), daily.PART_MAX_CHARS * 1.05)
        seen = [i for u in asked[:-1] for i in re.findall(r"^(n\d+) \|", u, re.M)]
        self.assertEqual(len(seen), 3300)  # каждая заметка просмотрена ровно один раз
        self.assertEqual(len(set(seen)), 3300)
        self.assertEqual(len(stories), 20)

    def test_empty_part_asked_again(self):
        self.assertEqual(len(self.run_select(3300, empty_first=True)[1]), len(self.run_select(3300)[1]) + 1)


class Price(unittest.TestCase):
    def cost(self, tokens):
        with mock.patch.dict(llm.spent, {"usd": 0.0, "calls": 0}):
            llm._account(llm.HAIKU, SimpleNamespace(input_tokens=tokens, output_tokens=0))
            return llm.spent["usd"]

    def test_long_prompt_costs_five_times_more(self):
        self.assertAlmostEqual(self.cost(80_000), 0.008)
        self.assertAlmostEqual(self.cost(200_000), 0.1)


if __name__ == "__main__":
    unittest.main()
