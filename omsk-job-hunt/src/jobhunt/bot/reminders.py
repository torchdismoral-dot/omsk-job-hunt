from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import escape

from ..db import DB

log = logging.getLogger(__name__)


def reminder_text(row) -> str:
    company = f" ({escape(row['company'])})" if row["company"] else ""
    return (
        "⏰ Напоминание об отклике\n"
        f"{escape(row['title'])}{company}\n\n"
        "Откликнулись? Отметьте статус в «Мои отклики» в приложении."
    )


async def send_reminders(bot, db: DB, now: datetime | None = None) -> int:
    moment = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    sent = 0
    for row in db.due_reminders(moment):
        try:
            await bot.send_message(row["user_id"], reminder_text(row), parse_mode="HTML")
        except Exception:
            log.exception("напоминание пользователю %s не ушло", row["user_id"])
            continue
        db.clear_reminder(row["user_id"], row["vacancy_id"])
        sent += 1
    return sent


async def reminders_job(bot, db_path: str) -> int:
    db = DB(db_path)
    try:
        sent = await send_reminders(bot, db)
        if sent:
            log.info("напоминаний об откликах отправлено: %s", sent)
        return sent
    finally:
        db.close()
