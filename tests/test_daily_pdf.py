import json
from pathlib import Path

from bot import daily_pdf

ROOT = Path(__file__).resolve().parent.parent


def test_pdf_page_from_archive():
    data = json.loads((ROOT / "archive" / "2026-12-01.json").read_text("utf-8"))
    page = daily_pdf.page_html(data)
    assert "Главное" in page and "Следим" in page
    assert page.count('<a href="') >= 20  # ссылки на издания кликабельные
    assert "1 декабря" in daily_pdf.caption(data)
