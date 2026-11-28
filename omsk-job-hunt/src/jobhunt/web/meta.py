"""Справочники для шторки Mini App.

Фронтенд не хранит свои копии списков: он забирает их из `/miniapp/meta.json`,
который собирается из тех же словарей, что и клавиатуры бота. Иначе подписи
сфер в чате и в шторке разъезжаются.

Regex-паттерны наружу не отдаются — только ключи и подписи.
"""

from __future__ import annotations

from ..bot.keyboards import SALARY_CHOICES
from ..bot.prefs import LOCATIONS, STOP_GROUPS
from ..filters import SPHERES

# Версия формата меты: фронт сверяет её при загрузке.
META_VERSION = 1

# Границы слайдера зарплаты. Фиксированные варианты кнопок (SALARY_CHOICES)
# остаются в мете как быстрые пресеты, но в шторке порог можно задать любой.
SALARY_SLIDER_MIN = 30_000
SALARY_SLIDER_MAX = 150_000
SALARY_SLIDER_STEP = 5_000
SALARY_SLIDER_DEFAULT = 40_000


def build_meta() -> dict:
    """Всё, что нужно шторке для отрисовки формы настроек."""
    return {
        "version": META_VERSION,
        "locations": [
            {"key": key, "label": label} for key, (label, _, _) in LOCATIONS.items()
        ],
        "spheres": [{"key": key, "label": label} for key, (label, _) in SPHERES.items()],
        "stop_groups": [
            {"key": key, "label": label} for key, (label, _) in STOP_GROUPS.items()
        ],
        "salary": {
            "min": SALARY_SLIDER_MIN,
            "max": SALARY_SLIDER_MAX,
            "step": SALARY_SLIDER_STEP,
            "default": SALARY_SLIDER_DEFAULT,
            "choices": list(SALARY_CHOICES),
        },
    }
