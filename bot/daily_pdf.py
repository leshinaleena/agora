"""PDF-версия утренней сводки: простой макет «как в Телеграме», не газетная вёрстка.
Собирается из уже готовой сводки (archive/ДАТА.json), запросов к Claude нет.
Запуск вручную: python -m bot.daily_pdf archive/2026-12-01.json out/svodka.pdf"""
from __future__ import annotations

import datetime as dt
import html
import json
import sys
from pathlib import Path

from . import feeds

ROOT = Path(__file__).resolve().parent.parent
e = html.escape

CSS = """
@font-face{font-family:Serif;src:url(FONTS/SourceSerif4.ttf)}
@font-face{font-family:Serif;font-style:italic;src:url(FONTS/SourceSerif4-Italic.ttf)}
@font-face{font-family:Sans;src:url(FONTS/Inter.ttf)}
@page{size:A4;margin:16mm 18mm 16mm;background:#fff;
 @bottom-center{content:counter(page) " / " counter(pages);font:8pt Sans;color:#8a8380}}
body{font:10.5pt/1.5 Serif;color:#1F1D1C}
a{color:#6D0B17;text-decoration:none;border-bottom:.5pt solid #c9a9ad}
header{background:#F2EAE4;border-radius:6pt;padding:12pt 16pt 11pt;border-left:4pt solid #6D0B17;margin-bottom:6pt}
.brand{font:700 21pt/1 Sans;letter-spacing:2pt;text-transform:uppercase;color:#6D0B17}
.kind{font:600 11pt Sans;margin-top:3pt}
.date,.wx{font:9pt Sans;color:#5c5552;margin-top:4pt}
h2{font:700 13pt Sans;color:#6D0B17;margin:16pt 0 6pt;padding-bottom:3pt;border-bottom:1pt solid #e3d6cd;page-break-after:avoid}
h3{font:700 12pt/1.3 Sans;margin:10pt 0 3pt;page-break-after:avoid}
h3 .n{display:inline-block;width:15pt;height:15pt;line-height:15pt;text-align:center;border-radius:8pt;background:#6D0B17;color:#fff;font-size:8.5pt;margin-right:6pt;vertical-align:1pt}
h4{font:600 10pt Sans;margin:9pt 0 2pt;page-break-after:avoid}
.lead{margin:0 0 4pt}
blockquote{margin:0 0 4pt;padding:5pt 10pt;background:#F2EAE4;border-left:2.5pt solid #6D0B17;border-radius:0 4pt 4pt 0}
.more{margin:2pt 0 3pt;padding-left:8pt;border-left:1.5pt solid #D9C7BC;font-size:.92em;color:#444}
article{page-break-inside:avoid;margin-bottom:6pt}
.src{font-style:italic;color:#5c5552;font-size:9.5pt}
p.src{margin:0}
ul{margin:0;padding-left:12pt} li{margin:0 0 4pt;page-break-inside:avoid}
li::marker{color:#6D0B17}
footer{margin-top:18pt;font:8.5pt Sans;color:#8a8380;text-align:center}
"""


def page_html(data: dict) -> str:
    from .daily import ATHENS, BRIEF_ORDER, MOSCOW, POST_TIME, ru_date
    blocked = feeds.no_link_domains()
    d = data["digest"]

    def refs(ids):
        seen, out = set(), []
        for sid in ids:
            s = data["links"].get(sid)
            if not s or s["name"] in seen:
                continue
            seen.add(s["name"])
            if any(dom in s["url"] or dom in s.get("home", "") for dom in blocked):
                out.append(e(s["name"]))
            else:
                out.append(f'<a href="{e(s["url"], quote=True)}">{e(s["name"])}</a>')
        return out

    def items(lst):
        li = []
        for b in lst:
            r = refs(b["source_ids"])
            lab = f'<b>{e(b["label"])}.</b> ' if b.get("label") else ""
            src = f' <span class="src">({", ".join(r)})</span>' if r else ""
            more = f'<div class="more">{e(b["details"])}</div>' if b.get("details") else ""
            li.append(f"<li>{lab}{e(b['text'])}{src}{more}</li>")
        return "<ul>" + "".join(li) + "</ul>"

    day = dt.date.fromisoformat(data["date"])
    hh, mm = map(int, POST_TIME.split(":"))
    t = dt.datetime.combine(day, dt.time(hh, mm), ATHENS)
    H = ['<header><div class="brand">Агора</div><div class="kind">Утренняя сводка</div>'
         f'<div class="date">{ru_date(day)} · Афины {t:%-H:%M} · Москва {t.astimezone(MOSCOW):%-H:%M}</div>'
         + (f'<div class="wx">{e(data["weather"])}</div>' if data.get("weather") else "") + "</header>"]
    H.append("<h2>Главное</h2>")
    for i, m in enumerate(d["main"], 1):
        r = refs(m["source_ids"])
        H.append(f'<article><h3><span class="n">{i}</span>{e(m["headline"])}</h3><p class="lead">{e(m["lead"])}</p>'
                 f'<blockquote>{e(m["details"])}</blockquote>'
                 + (f'<p class="src">Источники: {", ".join(r)}</p>' if r else "") + "</article>")
    if d.get("mood"):
        H.append("<h2>Что думают греки</h2>" + items(d["mood"]))
    if d.get("agenda"):
        H.append("<h2>Сегодня в повестке</h2>" + items(d["agenda"]))
    secs = [s for s in sorted(d["brief"], key=lambda s: BRIEF_ORDER.index(s["title"]) if s["title"] in BRIEF_ORDER else 99)
            if s["bullets"]]
    if secs:
        H.append("<h2>Коротко</h2>" + "".join(f"<h4>{e(s['title'])}</h4>" + items(s["bullets"]) for s in secs))
    if d.get("athens"):
        H.append("<h2>Афины сегодня</h2>" + items(d["athens"]))
    if d.get("watch"):
        H.append('<h2>Следим</h2><ul>' + "".join(f"<li>{e(w)}</li>" for w in d["watch"]) + "</ul>")
    H.append("<footer>Агора · утренняя сводка о Греции на русском</footer>")
    css = CSS.replace("FONTS", (ROOT / "fonts").as_uri())
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>Агора · сводка {data["date"]}</title>'
            f"<style>{css}</style></head><body>{''.join(H)}</body></html>")


def build(data: dict, path: Path) -> Path:
    import weasyprint
    path.parent.mkdir(parents=True, exist_ok=True)
    weasyprint.HTML(string=page_html(data), base_url=str(ROOT)).write_pdf(path)
    return path


def caption(data: dict) -> str:
    from .daily import ru_date
    return (f"<b>АГОРА · УТРЕННЯЯ СВОДКА</b>\n{ru_date(dt.date.fromisoformat(data['date']))}. "
            "Вся сводка одним файлом, ссылки кликабельные.")


if __name__ == "__main__":
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    print(build(json.loads(src.read_text("utf-8")), out))
