"""Детерминированная маршрутизация задачи по пресетам воркфлоу.

Маршрут выбирается по признакам задачи, без вызова модели: это дёшево и
предсказуемо. Свободная генерация шагов запрещена — набор пресетов фиксирован,
а обязательные проверки (критерии, линтер, аудит) нельзя убрать.
"""
from __future__ import annotations

import re

# Бюджеты нужны для экономии токенов: сложные маршруты получают больше
# попыток и контекста, простые — меньше.
PRESETS: dict[str, dict] = {
    "tiny": {
        "title": "Быстрый",
        "max_attempts": 2,
        "context_lines": 40,
        "about": "мелкая правка без проектирования",
    },
    "feature": {
        "title": "Доработка",
        "max_attempts": 3,
        "context_lines": 80,
        "about": "обычная доработка одного модуля",
    },
    "design": {
        "title": "Дизайн",
        "max_attempts": 3,
        "context_lines": 80,
        "about": "UI/UX: сначала дизайн и его проверка",
    },
    "app": {
        "title": "Приложение",
        "max_attempts": 4,
        "context_lines": 120,
        "about": "новое приложение или несколько слоёв",
    },
    "risky": {
        "title": "Рискованный",
        "max_attempts": 5,
        "context_lines": 120,
        "about": "безопасность, доступ, платежи, миграции",
    },
}

# Риск нельзя понизить: если сработал хотя бы один признак, маршрут risky.
_RISK = re.compile(
    r"авторизац|аутентификац|платеж|оплат|секрет|токен|парол|миграц|"
    r"крипт|сертификат|permission|auth|oauth|jwt|payment|secret|crypto|"
    r"terraform|deploy|drop\s+table|удал(и|ить)\s+данн",
    re.IGNORECASE,
)
_APP = re.compile(
    r"(?:приложен|проект|сервис|сайт|игр|бот|api)\w*[^.]{0,30}?с\s+нуля|"
    r"с\s+нуля\s+(?:приложен|проект|сервис|сайт|игр|бот|api)|"
    r"новое\s+приложение|новый\s+проект|разработай\s+приложение|"
    r"создай\s+приложение|микросервис|(?<![/\w-])mvp(?![-_/.\w])|"
    r"mvp\s*[-–—]?\s*(?:прилож|сервис|продукт|проект)|"
    r"from\s+scratch|new\s+app|scaffold|"
    r"полноценн(?:ое|ый)\s+(?:приложение|сервис)",
    re.IGNORECASE,
)
_DOCS = re.compile(
    r"документац|документ\b|\bdocs?\b|readme|инструкц|руководств|"
    r"справк|комментар|changelog",
    re.IGNORECASE,
)
_UI_ACTION = re.compile(
    r"(?:сдела|созда|добав|сверста|нарису|покаж|передела|поправ|измен|"
    r"реализу|обнов)\w*\s+(?:нов\w+\s+)?"
    r"(?:экран|интерфейс|меню|макет|ui\b|ux\b|верстк|анимац|кнопк|иконк)",
    re.IGNORECASE,
)
_DESIGN = re.compile(
    r"дизайн|ui\b|ux\b|интерфейс|экран|макет|figma|верстк|адаптив|"
    r"доступност|design|mockup|wireframe",
    re.IGNORECASE,
)
_TINY = re.compile(
    r"опечатк|кнопк|цвет|текст|переимен|мелк|поправ|typo|rename|"
    r"одн[ау]\s+строк|подпись|отступ",
    re.IGNORECASE,
)


def classify(text: str, *, stack: str = "") -> dict:
    """Вернуть маршрут и причины выбора. Не вызывает модель и не читает файлы."""
    low = " " + (text or "").lower().replace("ё", "е") + " "
    reasons: list[str] = []

    if _RISK.search(low):
        preset = "risky"
        reasons.append("найден риск: доступ, платежи, секреты или миграции")
    elif _APP.search(low):
        preset = "app"
        reasons.append("похоже на новый проект или несколько слоёв")
    elif _DOCS.search(low) and not _UI_ACTION.search(low):
        if _TINY.search(low) and len(low) < 160:
            preset = "tiny"
            reasons.append("небольшая правка документации")
        else:
            preset = "feature"
            reasons.append("правка документации без проектирования")
    elif _DESIGN.search(low):
        preset = "design"
        reasons.append("задача про интерфейс, дизайн или UX")
    elif _TINY.search(low) and len(low) < 160:
        preset = "tiny"
        reasons.append("небольшая локальная правка")
    else:
        preset = "feature"
        reasons.append("обычная доработка без проектирования")

    if stack:
        reasons.append(f"стек: {stack}")

    meta = PRESETS[preset]
    return {
        "preset": preset,
        "title": meta["title"],
        "about": meta["about"],
        "reasons": reasons,
        "risk": "high" if preset == "risky" else "normal",
        "max_attempts": meta["max_attempts"],
        "context_lines": meta["context_lines"],
    }


def describe(decision: dict) -> str:
    """Короткая строка для пользователя: маршрут и причина."""
    return (
        f"Маршрут: {decision['title']} ({decision['preset']}) — "
        + "; ".join(decision.get("reasons") or [])
    )
