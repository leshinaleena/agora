"""Проверка лент без обращений к Claude (бесплатно). Запуск: python -m bot.check_feeds"""
import os

from . import feeds


def main() -> None:
    items, report = feeds.collect(hours=26)
    per = {}
    for i in items:
        k = i.via or i.source
        per[k] = per.get(k, 0) + 1
    lines = ["| Издание | Статус | Свежих за сутки |", "|---|---|---|"]
    for name, status in report.items():
        lines.append(f"| {name} | {status} | {per.get(name, 0)} |")
    ok = sum(1 for s in report.values() if s.startswith("ok"))
    lines.append(f"\nРаботают {ok} из {len(report)} лент, свежих заметок всего: {len(items)}.")
    # Проверяем, открываются ли сами статьи (по одной на издание)
    lines += ["", "| Издание | Текст статьи |", "|---|---|"]
    done = set()
    for i in items:
        k = i.via or i.source
        if k in done:
            continue
        done.add(k)
        n = len(feeds.read_article(i))
        where = f", статья на {i.link.split('/')[2]}" if i.via and "news.google" not in i.link else ""
        lines.append(f"| {k} | {'открывается' if n > 600 else 'только анонс'} ({n} знаков{where}) |")
    text = "\n".join(lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Проверка лент\n\n" + text + "\n")


if __name__ == "__main__":
    main()
