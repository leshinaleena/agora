"""Будильник утренней сводки, который не зависит от расписания GitHub.

GitHub выполняет `schedule` с опозданием на 4–9 часов (27–29.11.2026), а запуск
по кнопке (workflow_dispatch) стартует сразу. Поэтому timer.yml работает эстафетой:
каждый запуск ждёт до ближайшего события (не дольше 5 ч 30 мин, у GitHub предел 6 ч),
выполняет его и запускает сам себя заново.

События по Афинам:
  05:40 — собрать и опубликовать сводку в 7:30 (daily.yml publish=yes post_at=07:30)
  06:15 — запасной запуск того же; если сводка уже вышла или собирается, он ничего не делает
  07:47 — контроль (watchdog.yml): если сводки нет, перезапуск и сообщение Лене
  09:00 по понедельникам — газета за прошлую неделю (weekly.yml), черновиком Лене в личку
  09:45 по понедельникам — запасной запуск; если черновик уже отправлен, ничего не делает
Защита от двойной публикации — в daily.py (SKIP_IF_SENT) и в concurrency daily.yml.
"""
import datetime as dt
import os
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

ATHENS = ZoneInfo("Europe/Athens")
EVENTS = [
    ("05:40", ["daily.yml", "-f", "publish=yes", "-f", "post_at=07:30"]),
    ("06:15", ["daily.yml", "-f", "publish=yes", "-f", "post_at=07:30"]),
    ("07:47", ["watchdog.yml"]),
    ("09:00", ["weekly.yml", "-f", "publish=draft"]),
    ("09:45", ["weekly.yml", "-f", "publish=draft"]),
]
MONDAY_ONLY = {"weekly.yml"}
WEEKLY_FROM = dt.date(2027, 1, 4)  # первый выпуск газеты после перерыва
MAX_WAIT = 5.5 * 3600   # одна часть эстафеты
GRACE = dt.timedelta(minutes=2)  # событие, наступившее только что, ещё выполняем
REPO = os.environ.get("GITHUB_REPOSITORY", "leshinaleena/agora")


def now() -> dt.datetime:
    return dt.datetime.now(ATHENS)


def next_event(t: dt.datetime):
    for day in (t.date(), t.date() + dt.timedelta(days=1)):
        for hhmm, args in EVENTS:
            if args[0] in MONDAY_ONLY and (day.weekday() != 0 or day < WEEKLY_FROM):
                continue
            hh, mm = map(int, hhmm.split(":"))
            at = dt.datetime.combine(day, dt.time(hh, mm), ATHENS)
            if at > t - GRACE:
                return at, args
    raise RuntimeError("нет события")


def run(workflow_args: list[str]) -> None:
    cmd = ["gh", "workflow", "run", *workflow_args, "-R", REPO, "--ref", "main"]
    print("→", " ".join(cmd), flush=True)
    for attempt in range(5):
        if subprocess.run(cmd).returncode == 0:
            return
        time.sleep(20 * (attempt + 1))
    print("не удалось запустить", workflow_args[0], file=sys.stderr)


def main() -> None:
    at, args = next_event(now())
    wait = (at - now()).total_seconds()
    print(f"Сейчас {now():%d.%m %H:%M} по Афинам, ближайшее событие {at:%d.%m %H:%M}: {args[0]}", flush=True)
    if wait > MAX_WAIT:
        time.sleep(MAX_WAIT)
    else:
        time.sleep(max(0, wait))
        run(args)
        # Подождать, пока событие не выйдет из окна GRACE, чтобы следующий запуск его не повторил
        time.sleep(max(0, (at + GRACE + dt.timedelta(minutes=1) - now()).total_seconds()))
    run(["timer.yml"])  # следующая часть эстафеты


if __name__ == "__main__":
    main()
