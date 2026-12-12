# -*- coding: utf-8 -*-
"""Личный словарь ударений: применяется ПОВЕРХ RUAccent и всегда выигрывает.

Зачем отдельный шаг, а не `custom_dict` у RUAccent: у RUAccent есть список из
19 741 «омографа» (нача́ла/начала́, фено́мен, ша́рфы и другие), и для слов из этого
списка **нейросеть перебивает словарь** — проверено: и встроенный словарь, и
`custom_dict`, и даже предварительная разметка текста проигрывают модели. Поэтому
свои варианты мы накладываем ПОСЛЕ RUAccent: находим в размеченном тексте слова,
которые есть в нашем списке, и заменяем их на своё написание с ударением.

Регистр сохраняем: «Твери» → «твер+и» превращается обратно в «Твер+и».
"""
import re
from pathlib import Path

#: Слова в тексте: русские буквы и дефис (знак «+» уже может стоять от RUAccent).
_WORD = re.compile(r"[А-Яа-яЁё+-]+")


def load_personal(path: Path) -> dict:
    """Читает TSV «слово<TAB>сл+ово». Строки с «#» — комментарии."""
    table = {}
    if not Path(path).is_file():
        return table
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1].strip():
            table[parts[0].strip().lower()] = parts[1].strip()
    return table


def _match_case(source: str, replacement: str) -> str:
    """Подгоняет регистр замены под исходное слово («Твери» → «Твер+и»)."""
    if source[:1].isupper() and replacement[:1].islower():
        return replacement[:1].upper() + replacement[1:]
    if source.isupper() and len(source) > 1:
        return replacement.upper()
    return replacement


def apply_personal(text: str, table: dict) -> str:
    """Заменяет слова из личного списка на свои варианты с ударением.

    Вызывать ДО `restore_marks`: слова, размеченные автором текста (Кара пометила
    омограф), в этот момент лежат в заглушках и потому не затрагиваются. А метки,
    которые поставил RUAccent, мы вправе исправить — для этого знак «+» из слова
    снимаем перед поиском в списке.
    """
    if not table or not text:
        return text

    def replace(match):
        token = match.group(0)
        bare = token.replace("+", "").lower()
        replacement = table.get(bare)
        if replacement is None:
            return token
        return _match_case(token.replace("+", ""), replacement)

    return _WORD.sub(replace, text)


#: Заглушка для «спрятанных» слов: только согласные и цифры, чтобы RUAccent не
#: пытался поставить в ней ударение (у неё нет гласных) и не считал её омографом.
def protect_marks(text: str):
    """Временно прячет слова с готовой разметкой («п+исала») от RUAccent.

    Зачем: модель омографов ПЕРЕБИВАЕТ пришедшие метки — проверено на «п+исала»
    (она возвращает своё «пис+ала», хотя владелец имел в виду «пи́сать»). Если
    текст размечает сама Кара (она автор фразы и знает смысл), её метки надо
    сохранить: подменяем такие слова заглушками, после обработки возвращаем.

    Возвращает (текст с заглушками, список спрятанных слов).
    """
    hidden = []

    def replace(match):
        word = match.group(0)
        if "+" not in word:
            return word
        hidden.append(word)
        return "XQZ%dZQX" % (len(hidden) - 1)

    protected = _WORD.sub(replace, text)
    return protected, hidden


def restore_marks(text: str, hidden: list) -> str:
    """Возвращает спрятанные слова на место (вместе с их метками)."""
    for index, word in enumerate(hidden or []):
        text = text.replace("XQZ%dZQX" % index, word)
    return text