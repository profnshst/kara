# -*- coding: utf-8 -*-
"""Нормализация текста перед синтезом: символы и сокращения → произносимые слова.

Зачем: облако (edge-tts) нормализует текст само, а локальная F5 — нет. Из-за
этого «около +3 °C» звучало как «около 3с»: буква «C» в «°C» читалась отдельным
символом. Проверка на живой модели показала, что цифры F5 тоже читает плохо
(«У тебя 3 письма.» → «У тебя!», «Стоит 1000 рублей.» → «Стоит ты састать?»),
поэтому числа разворачиваются в слова, а не остаются цифрами.

Порядок обработки в движке: нормализация → RUAccent (ударения и «ё») → синтез.
Именно такой: если расставить ударения раньше, нормализация их съест.

Свой преобразователь чисел написан вместо num2words осознанно: у num2words
лицензия **LGPL** (а не MIT, как предполагалось), и он тянет зависимость docopt.
Здесь нужен всего один язык и один диапазон, поэтому 60 строк своего кода
дешевле лишней лицензии.
"""
import re

# --- числа в слова -----------------------------------------------------------
_ONES_M = ("", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_ONES_F = ("", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
_TEENS = ("десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
          "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать")
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят",
         "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот",
             "семьсот", "восемьсот", "девятьсот")

_SCALES = (
    (10 ** 9, ("миллиард", "миллиарда", "миллиардов"), _ONES_M),
    (10 ** 6, ("миллион", "миллиона", "миллионов"), _ONES_M),
    (10 ** 3, ("тысяча", "тысячи", "тысяч"), _ONES_F),
)


def plural_form(number, forms):
    """Русская форма по числу: 1 градус, 2 градуса, 5 градусов."""
    value = abs(int(number)) % 100
    if 11 <= value <= 14:
        return forms[2]
    value %= 10
    if value == 1:
        return forms[0]
    if 2 <= value <= 4:
        return forms[1]
    return forms[2]


def _under_thousand(number: int, feminine: bool) -> list:
    ones = _ONES_F if feminine else _ONES_M
    words = []
    hundreds, rest = divmod(number, 100)
    if hundreds:
        words.append(_HUNDREDS[hundreds])
    if 10 <= rest <= 19:
        words.append(_TEENS[rest - 10])
    else:
        tens, unit = divmod(rest, 10)
        if tens:
            words.append(_TENS[tens])
        if unit:
            words.append(ones[unit])
    return words


def num_to_words(value, feminine: bool = False) -> str:
    """Целое число в слова: 0 → «ноль», 1000 → «одна тысяча», 2500 → «две тысячи пятьсот».

    ``feminine`` нужен для дробной части: «две десятых», а не «два десятых».
    """
    number = int(value)
    if number == 0:
        return "ноль"
    sign = "минус " if number < 0 else ""
    number = abs(number)
    if number >= 10 ** 12:
        return str(value)          # такие числа не нормализуем: пусть читает как сможет
    words = []
    for scale, forms, _ones in _SCALES:
        if number >= scale:
            count, number = divmod(number, scale)
            words.extend(_under_thousand(count, feminine=(scale == 10 ** 3)))
            words.append(plural_form(count, forms))
    if number:
        words.extend(_under_thousand(number, feminine=feminine))
    return sign + " ".join(words)


def _number_phrase(raw: str) -> str:
    """«3» → «три», «3,5» → «три целых пять десятых», «-2» → «минус два»."""
    text = raw.replace("−", "-").replace("\u2013", "-").strip()
    sign = ""
    if text.startswith("+"):
        sign, text = "плюс ", text[1:]
    elif text.startswith("-"):
        sign, text = "минус ", text[1:]
    text = text.replace(" ", "").replace("\u00a0", "")
    if "," in text or "." in text:
        whole, _, frac = re.split(r"[,.]", text, maxsplit=1)[0], None, re.split(r"[,.]", text, maxsplit=1)[1]
        #: Целая часть при «целая/целых» — женского рода: «одна целая».
        whole_words = num_to_words(int(whole or 0), feminine=True)
        frac = re.sub(r"\D", "", frac)
        if frac:
            #: Три формы, а не две: plural_form ждёт «одна / две / пять».
            #: С двумя формами любое дробное число («12,7 %», «325,40 ₽») валило
            #: нормализацию IndexError, и текст уходил в синтез с цифрами —
            #: владелец слышал «тараторенье» и сбитый липсинк (разбор 03.12.2026).
            scale = {1: ("десятая", "десятых", "десятых"),
                     2: ("сотая", "сотых", "сотых"),
                     3: ("тысячная", "тысячных", "тысячных")}.get(len(frac))
            #: Дробная часть — женского рода: «две десятых», а не «два десятых».
            tail = num_to_words(int(frac), feminine=True)
            if scale:
                #: Согласуем с ЦЕЛОЙ частью: «одна целая пять десятых»,
                #: «двенадцать целых семь десятых», «ноль целых одна десятая».
                form = ("целая" if int(whole or 0) % 10 == 1
                        and int(whole or 0) % 100 != 11 else "целых")
                return "%s%s %s %s %s" % (sign, whole_words, form, tail,
                                          plural_form(int(frac), scale))
            return "%s%s запятая %s" % (sign, whole_words, tail)
        return sign + whole_words
    return sign + num_to_words(int(text or 0))


# --- единицы и сокращения ----------------------------------------------------
_UNITS = (
    # порядок важен: сначала составные, потом одиночные
    #: «км/ч» и «м/с» здесь НЕ перечисляем: их обрабатывают _KM и _MS, где число
    #: превращается в слова и согласуется падеж («четыре метра в секунду», а не
    #: «четыре метров в секунду»). Фиксированная строка это ломала.
)

_ABBREV = (
    (re.compile(r"\bт\.\s*е\.", re.IGNORECASE), "то есть"),
    (re.compile(r"\bт\.\s*д\.", re.IGNORECASE), "так далее"),
    (re.compile(r"\bт\.\s*п\.", re.IGNORECASE), "тому подобное"),
    (re.compile(r"\bт\.\s*к\.", re.IGNORECASE), "так как"),
    (re.compile(r"\bул\.", re.IGNORECASE), "улица"),
    (re.compile(r"\bг\.\s*(?=\d{4})", re.IGNORECASE), "год "),   # «г. 2026»
)

#: «°C» с латинской C и «°С» с кириллической С — это РАЗНЫЕ символы, нужны оба.
#: Число целиком: «1 250» — одно число (пробел разделяет тысячи), «12,7» —
#: дробное. Без этого «1 250 рублей» звучало как «один двести пятьдесят».
_NUMBER = r"[+\-\u2212]?(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d+)(?:[.,]\d+)?"
#: Правила единиц подставляют образец ЧЕРЕЗ КОНКАТЕНАЦИЮ: знак «%» внутри
#: шаблона сломал бы форматирование через «%».
_DEGREE = re.compile(r"(?P<num>" + _NUMBER + r")\s*°\s*(?P<unit>[CFСс])?")
_PERCENT = re.compile(r"(?P<num>" + _NUMBER + r")\s*%")
_RUBLES = re.compile(r"(?P<num>" + _NUMBER + r")\s*(?:₽|руб\.|руб\b)")
#: «км/ч» и «км» — РАЗНЫЕ единицы: «пять километров» и «пять километров в час».
_KMH = re.compile(r"(?P<num>" + _NUMBER + r")\s*км\s*/\s*ч\b")
_KM = re.compile(r"(?P<num>" + _NUMBER + r")\s*км\b")
_MS = re.compile(r"(?P<num>" + _NUMBER + r")\s*м/с\b")
_ANY_NUMBER = re.compile(_NUMBER)

#: Порядковые числительные 1…31 в среднем роде — для дат: «двадцать второе ноября».
#: Перед названием месяца число в русском всегда порядковое, а не количественное.
_ORDINALS_NEUTER = {
    1: "первое", 2: "второе", 3: "третье", 4: "четвёртое", 5: "пятое",
    6: "шестое", 7: "седьмое", 8: "восьмое", 9: "девятое", 10: "десятое",
    11: "одиннадцатое", 12: "двенадцатое", 13: "тринадцатое", 14: "четырнадцатое",
    15: "пятнадцатое", 16: "шестнадцатое", 17: "семнадцатое", 18: "восемнадцатое",
    19: "девятнадцатое", 20: "двадцатое", 30: "тридцатое",
}
_ORDINAL_TENS = {2: "двадцать", 3: "тридцать"}

#: Месяцы в родительном падеже: единственный признак, что число перед ним — день месяца.
_MONTHS = ("январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август",
           "сентябр", "октябр", "ноябр", "декабр")
_MONTH_PATTERN = r"(?:январ[яе]|феврал[яе]|марта|апрел[яе]|мая|июн[яе]|июл[яе]|августа|сентябр[яе]|октябр[яе]|ноябр[яе]|декабр[яе])"
_DATE = re.compile(r"\b(?P<day>\d{1,2})\s+(?P<month>%s)\b" % _MONTH_PATTERN, re.IGNORECASE)


def ordinal_neuter(number: int) -> str:
    """22 → «двадцать второе», 1 → «первое», 31 → «тридцать первое»."""
    number = int(number)
    if number in _ORDINALS_NEUTER:
        return _ORDINALS_NEUTER[number]
    tens, unit = divmod(number, 10)
    if tens in _ORDINAL_TENS and unit in _ORDINALS_NEUTER:
        return "%s %s" % (_ORDINAL_TENS[tens], _ORDINALS_NEUTER[unit])
    return num_to_words(number)      # на всякий случай: число вне 1…31


def normalize_text(text: str) -> str:
    """Символы и сокращения → слова. Уже правильный текст не меняется.

    Ударения сюда попадать не должны (их ставит RUAccent ПОСЛЕ), но если попали —
    знак «+» внутри слова не трогаем: правило знака срабатывает только перед цифрой.
    """
    if not text:
        return text
    result = text

    for pattern, replacement, _unused in _UNITS:
        result = pattern.sub(replacement, result)

    def degree(match):
        phrase = _number_phrase(match.group("num"))
        unit = (match.group("unit") or "").upper()
        if unit == "F":
            return phrase + " градусов по Фаренгейту"
        number = _leading_number(match.group("num"))
        return "%s %s" % (phrase, plural_form(number, ("градус", "градуса", "градусов")))

    def percent(match):
        phrase = _number_phrase(match.group("num"))
        return "%s %s" % (phrase, plural_form(_leading_number(match.group("num")),
                                              ("процент", "процента", "процентов")))

    def roubles(match):
        phrase = _number_phrase(match.group("num"))
        return "%s %s" % (phrase, plural_form(_leading_number(match.group("num")),
                                              ("рубль", "рубля", "рублей")))

    def kilometres(match):
        phrase = _number_phrase(match.group("num"))
        return "%s %s" % (phrase, plural_form(_leading_number(match.group("num")),
                                              ("километр", "километра", "километров")))

    def kilometres_hour(match):
        phrase = _number_phrase(match.group("num"))
        return "%s %s в час" % (phrase, plural_form(_leading_number(match.group("num")),
                                                  ("километр", "километра", "километров")))

    def metres(match):
        phrase = _number_phrase(match.group("num"))
        return "%s %s в секунду" % (phrase, plural_form(_leading_number(match.group("num")),
                                                      ("метр", "метра", "метров")))

    result = _DEGREE.sub(degree, result)
    result = _PERCENT.sub(percent, result)
    result = _RUBLES.sub(roubles, result)
    result = _KMH.sub(kilometres_hour, result)
    result = _KM.sub(kilometres, result)
    result = _MS.sub(metres, result)

    # Даты: «22 ноября» → «двадцать второе ноября». Перед месяцем число всегда
    # порядковое; «в 22 часа» и «22 градуса» при этом остаются количественными,
    # потому что месяц — единственный признак.
    def date(match):
        day = int(match.group("day"))
        if not 1 <= day <= 31:
            return match.group(0)
        return "%s %s" % (ordinal_neuter(day), match.group("month"))

    result = _DATE.sub(date, result)

    for pattern, replacement in _ABBREV:
        # «…и т.д.» — точка после сокращения заодно закрывает предложение,
        # поэтому возвращаем её, если сокращение стояло в самом конце текста.
        result = pattern.sub(
            lambda match, rep=replacement: rep + ("." if match.end() >= len(result) else ""),
            result)

    # «ул. Ленина, д. 5» → «улица Ленина, дом 5» (только в этом контексте:
    # «д.» само по себе может быть «деревня» или «дом» — не угадываем)
    result = re.sub(r"(?<=улица\s)([^,]{1,40}),\s*д\.\s*(\d+)",
                    lambda m: "%s, дом %s" % (m.group(1), m.group(2)), result)

    # всё, что осталось цифрами, — в слова (F5 плохо читает цифры)
    result = _ANY_NUMBER.sub(lambda m: _number_phrase(m.group(0)), result)

    result = re.sub(r"\s{2,}", " ", result)
    result = re.sub(r"\s+([,.;:!?])", r"\1", result)
    return result.strip()


def _leading_number(raw: str):
    """Числовое значение фразы («+3,5» → 4? нет — берём целую часть для формы)."""
    text = raw.replace("−", "-").replace(",", ".").strip()
    match = re.search(r"\d+(?:\.\d+)?", text)
    if not match:
        return 0
    value = float(match.group(0))
    return int(value)


if __name__ == "__main__":
    examples = [
        "Хозяин, сегодня в Твери около +3 °C, дождь, "
        "ощущается как около −2 °C, ветер юго-восточный",
        "Скидка 50 % на всё до 1000 ₽",
        "Скорость 60 км/ч, ветер 5 м/с",
        "У тебя 3 письма, т.е. немного",
        "Сегодня 12 °С и 1 °C ночью",
        "Температура три градуса, всё хорошо",
    ]
    for text in examples:
        print("ДО : %s" % text)
        print("ПОСЛЕ: %s" % normalize_text(text))
        print()

