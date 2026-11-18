"""Одно место, где Кара узнаёт «сейчас».

Зачем отдельный модуль: строка о текущем времени нужна в промпте на КАЖДЫЙ
запрос к модели — иначе в долгой сессии и при переходе через полночь дата
«замерзает» и Кара врёт. Та же «сейчас» нужна напоминаниям и любым текстам
«сегодня/сейчас», поэтому формат и источник времени живут здесь, а не в копиях.

Пояс (почему не всегда «Europe/Moscow»)
---------------------------------------
Имя зоны берём у системы, если она его сообщает: переменная TZ, зона с ключом
(zoneinfo) или имя со слэшем. Windows отдаёт только локализованное «RTZ 2
(зима)», а таблиц IANA в сборке нет, поэтому в таком случае показываем смещение
«UTC+03:00»: это честно, всегда доступно и не требует зашитых названий.
"""

import datetime
import os

#: Дни недели и месяцы по-русски: модель должна читать дату словами.
WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)
MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def now() -> datetime.datetime:
    """Местное время системы с часовым поясом (одна точка для всего ядра)."""
    return datetime.datetime.now().astimezone()


def zone_name(moment: datetime.datetime = None) -> str:
    """Имя часового пояса: IANA от системы, иначе смещение «UTC+ЧЧ:ММ».

    Никогда не бросает: неизвестный или сломанный пояс — просто смещение или
    пустая строка, а не сбой запроса к модели.
    """
    moment = moment if moment is not None else now()
    env = str(os.environ.get("TZ", "") or "").strip()
    if env:
        return env
    info = getattr(moment, "tzinfo", None)
    key = getattr(info, "key", None)
    if isinstance(key, str) and "/" in key:
        return key
    try:
        name = str(info.tzname(moment) or "") if info is not None else ""
    except Exception:  # noqa: BLE001 — сломанный пояс не должен ломать запрос
        name = ""
    if "/" in name:
        return name
    try:
        offset = moment.utcoffset()
    except Exception:  # noqa: BLE001 — как и выше: молча уходим к смещению
        offset = None
    if offset is None:
        return ""
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, minutes = divmod(total // 60, 60)
    return "UTC%s%02d:%02d" % (sign, hours, minutes)


def now_line(moment: datetime.datetime = None) -> str:
    """Строка «Сейчас: суббота, 7 ноября 2026, 20:26 (UTC+03:00)».

    Считается на момент вызова: в промпт она попадает при каждом запросе.
    """
    moment = moment if moment is not None else now()
    line = "Сейчас: %s, %d %s %d, %s" % (
        WEEKDAYS[moment.weekday()],
        moment.day,
        MONTHS[moment.month - 1],
        moment.year,
        moment.strftime("%H:%M"),
    )
    zone = zone_name(moment)
    return line + (" (%s)" % zone if zone else "")


def stamp(fmt: str, moment: datetime.datetime = None) -> str:
    """Метка времени для журналов и заметок — от того же «сейчас»."""
    moment = moment if moment is not None else now()
    return moment.strftime(fmt)


def moment_after(minutes: float) -> datetime.datetime:
    """Момент «сейчас плюс N минут»: напоминания считают время тем же «сейчас»."""
    return now() + datetime.timedelta(minutes=float(minutes))


def now_iso() -> str:
    """Метка момента приёма реплики: ISO с поясом (хранится вместе с сообщением).

    Именно ISO, а не готовая строка: формат показа модели — дело отдельное, и
    его можно менять, не переписывая историю диалога.
    """
    return now().replace(microsecond=0).isoformat()


def mark_label(ts) -> str:
    """«07.11.2026 22:41» из ISO-метки; пустая строка, если метки нет или она битая."""
    if not ts:
        return ""
    try:
        moment = datetime.datetime.fromisoformat(str(ts))
    except (TypeError, ValueError):
        return ""
    return moment.strftime("%d.%m.%Y %H:%M")


def mark(text: str, ts, note: str = "") -> str:
    """«(07.11.2026 22:41, говорит Хозяин) текст» — только для контекста модели.

    Без метки и без примечания (старая история) возвращает текст как есть: ни
    пустых скобок, ни заглушек.

    `note` — короткая пометка говорящего. Она нужна ПРЯМО В РЕПЛИКЕ, а не только
    в системном промпте: 18.11.2026 опознание было верным (профиль «[8 символов]»,
    сходство 0.74), но Кара продолжала обращаться «Анна» — её тянула история
    разговора. Пометка на самой реплике сильнее: модель видит её на том
    сообщении, которое отвечает.
    """
    parts = [part for part in (mark_label(ts), str(note or "").strip()) if part]
    if not parts:
        return text
    return "(%s) %s" % (", ".join(parts), text)

