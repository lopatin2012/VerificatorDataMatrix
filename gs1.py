"""GS1 Application Identifier parsing and validation for GS1 DataMatrix.

The authoritative AI syntax (length, separator, date/check-digit components,
allowed character set, requires/excludes) comes from ``gs1_ai_data.AI_SPECS``,
generated from the GS1 ref.gs1.org Application Identifiers JSON-LD.
"""
import datetime
import re
from functools import lru_cache

from gs1_ai_data import AI_SPECS

# Russian labels/descriptions for the AIs commonly seen in production.
# Rare AIs fall back to the official GS1 title from AI_SPECS.
AI_TABLE = {
    "00": ("SSCC", "Серийный код транспортной упаковки", 18),
    "01": ("GTIN", "Глобальный номер товара", 14),
    "02": ("CONTENT", "GTIN упаковки", 14),
    "03": ("MTO_GTIN", "GTIN товара под заказ", 14),
    "10": ("LOT", "Номер партии", None),
    "11": ("PROD_DATE", "Дата производства", 6),
    "12": ("DUE_DATE", "Срок оплаты", 6),
    "13": ("PACK_DATE", "Дата упаковки", 6),
    "15": ("BEST_BEFORE", "Годен до", 6),
    "16": ("SELL_BY", "Продать до", 6),
    "17": ("EXPIRY", "Срок годности", 6),
    "20": ("VARIANT", "Вариант продукта", 2),
    "21": ("SERIAL", "Серийный номер", None),
    "22": ("CPV", "Количество дополнительных продуктов", None),
    "235": ("TPX", "Идентификатор третьей стороны", None),
    "240": ("ADDID", "Дополнительный идентификатор продукта", None),
    "241": ("CUSTNO", "Номер заказчика", None),
    "242": ("MTO_VARIANT", "Вариант товара под заказ", None),
    "243": ("PCN", "Номер компонента", None),
    "250": ("SECONDARY", "Вторичный серийный номер", None),
    "251": ("REF", "Ссылка на исходный документ", None),
    "253": ("GDTI", "Глобальный идентификатор типа документа", None),
    "254": ("GLN_EXT", "Расширение GLN", None),
    "255": ("GCN", "Глобальный номер купона", None),
    "30": ("COUNT", "Количество", None),
    "37": ("COUNT", "Количество единиц", None),
    "90": ("INTERNAL", "Внутренний идентификатор", None),
    "91": ("KEY", "Ключ проверки", None),
    "92": ("SG", "Электронная подпись", None),
    "93": ("EXT", "Дополнительные данные", None),
    "94": ("INTERNAL", "Внутренний идентификатор", None),
    "95": ("INTERNAL", "Внутренний идентификатор", None),
    "96": ("INTERNAL", "Внутренний идентификатор", None),
    "97": ("INTERNAL", "Внутренний идентификатор", None),
    "98": ("INTERNAL", "Внутренний идентификатор", None),
    "99": ("INTERNAL", "Внутренний идентификатор", None),
    "400": ("ORDERNO", "Номер заказа", None),
    "401": ("GINC", "Идентификатор груза", None),
    "402": ("GSIN", "Глобальный идентификатор отправки", 17),
    "403": ("ROUTE", "Маршрут", None),
    "410": ("SHIPTO", "GLN пункта доставки", 13),
    "411": ("BILLTO", "GLN плательщика", 13),
    "412": ("PURCHASE_FROM", "GLN продавца", 13),
    "413": ("SHIP_FOR", "GLN получателя груза", 13),
    "414": ("LOCNO", "GLN физического расположения", 13),
    "415": ("PAY_TO", "GLN получателя платежа", 13),
    "416": ("PROD_SERV_LOC", "GLN производства/услуги", 13),
    "417": ("PARTY", "GLN участника", 13),
    "420": ("SHIPTO_POST", "Почтовый индекс доставки", None),
    "421": ("SHIPTO_POST_INTL", "Почтовый индекс доставки с кодом страны", None),
    "422": ("ORIGIN", "Страна происхождения", 3),
    "7001": ("NSN", "Национальный номер запаса", 13),
    "7002": ("MEAT", "Классификация мяса", None),
    "7003": ("EXPIRY_DT", "Дата и время истечения срока", 10),
    "7004": ("REF_7004", "Ссылка на документ", None),
    "7006": ("FIRST_FREEZE", "Дата заморозки", 6),
    "7007": ("HARVEST_DATE", "Дата сбора урожая", None),
    "7010": ("PROD_METHOD", "Способ производства", None),
    "7030": ("PROCESSOR", "Код процессора", None),
    "710": ("NHRN_PZN", "Национальный номер PZN", None),
    "711": ("NHRN_CIP", "Национальный номер CIP", None),
    "712": ("NHRN_CN", "Национальный номер CN", None),
    "713": ("NHRN_DRN", "Национальный номер DRN", None),
    "714": ("NHRN_AIM", "Национальный номер AIM", None),
    "715": ("NHRN_NDC", "Национальный номер NDC", None),
    "8001": ("ROLL", "Параметры рулона", 14),
    "8002": ("CMT", "Идентификатор мобильного устройства", None),
    "8003": ("GRAI", "Глобальный идентификатор возвратной тары", None),
    "8004": ("GIAI", "Глобальный идентификатор актива", None),
    "8005": ("PRICE", "Цена за единицу", 6),
    "8006": ("ITIP", "GTIN и частей", 18),
    "8007": ("IBAN", "Международный номер банковского счёта", None),
    "8008": ("PROD_DT", "Дата и время производства", None),
    "8010": ("CPID", "Идентификатор компонента", None),
    "8011": ("CPID_SERIAL", "Серийный номер компонента", None),
    "8012": ("VERSION", "Версия", None),
    "8013": ("GMN", "Глобальный номер модели", None),
    "8017": ("GSRN_PROVIDER", "GSRN поставщика", 18),
    "8018": ("GSRN_RECIPIENT", "GSRN получателя", 18),
    "8019": ("SRIN", "Идентификатор услуги", None),
    "8020": ("PAYREF", "Ссылка на платёж", None),
    "8026": ("ITIP_CONTENT", "ITIP содержимого", None),
    "8110": ("CPN", "Данные купона", None),
    "8111": ("POINTS", "Баллы лояльности", 4),
    "8112": ("CPN_EXT", "Дополнительные данные купона", None),
    "8200": ("PRODURL", "Ссылка на продукт", None),
}

_MEASURE_AIS = {
    "310": "Вес нетто", "311": "Длина", "312": "Ширина", "313": "Высота",
    "314": "Площадь", "315": "Объём", "316": "Объём",
    "320": "Вес нетто", "321": "Длина", "322": "Ширина", "323": "Высота",
    "324": "Площадь", "325": "Объём", "326": "Объём",
    "327": "Длина", "328": "Ширина", "329": "Высота",
    "330": "Масса брутто", "331": "Длина", "332": "Ширина",
    "333": "Высота", "334": "Площадь", "335": "Объём", "336": "Объём",
    "337": "Масса нетто на единицу длины",
    "340": "Объём нетто", "341": "Длина", "342": "Ширина",
    "343": "Высота", "344": "Площадь", "345": "Объём", "346": "Объём",
    "347": "Объём",
    "348": "Толщина", "349": "Ширина", "350": "Площадь",
    "351": "Длина", "352": "Ширина", "353": "Высота",
    "354": "Площадь", "355": "Объём", "356": "Объём", "357": "Объём",
    "360": "Объём нетто", "361": "Объём",
    "362": "Объём", "363": "Объём", "364": "Объём",
    "365": "Объём", "366": "Объём", "367": "Объём",
    "368": "Объём", "369": "Объём",
}

_UNIT_BY_PREFIX = {
    "31": "кг", "32": "м", "33": "кг", "34": "л",
    "35": "м", "36": "л", "37": "кг",
}

_AMOUNT_AIS = ("390", "391", "392", "393", "394", "395")
_DATE_AI = ("11", "12", "13", "15", "16", "17", "7003", "7006", "7007",
            "7250")


def _spec(ai):
    return AI_SPECS.get(ai)


def _ru_meta(ai, spec):
    """Return (name, description, fixed_length_or_None)."""
    ru = AI_TABLE.get(ai)
    if ru is not None:
        fixed = spec[2] if spec is not None else ru[2]
        return ru[0], ru[1], fixed
    if len(ai) == 4 and ai.isdigit() and ai[:3] in _AMOUNT_AIS:
        return f"{ai[:3]}n", "Сумма", spec[2] if spec else None
    if len(ai) == 4 and ai.isdigit() and ai[:3] in _MEASURE_AIS:
        unit = _UNIT_BY_PREFIX.get(ai[:2], "")
        desc = _MEASURE_AIS[ai[:3]]
        if unit:
            desc = f"{desc}, {unit}"
        return f"{ai[:3]}n", desc, spec[2] if spec else None
    if spec is not None:
        title = spec[0] or ai
        return title, f"Элемент GS1: {title}", spec[2]
    return ai, "", None


def ai_info(ai):
    """Look up an AI: (name, description, fixed_length_or_None)."""
    spec = _spec(ai)
    if spec is None:
        return None
    return _ru_meta(ai, spec)


@lru_cache(maxsize=600)
def _ai_regex(ai):
    spec = _spec(ai)
    if spec is None or not spec[8]:
        return None
    try:
        return re.compile("^" + spec[8] + "$")
    except re.error:
        return None


def _match_ai(s, i):
    """Longest AI starting at position `i`, or None."""
    for length in (4, 3, 2):
        if i + length <= len(s):
            ai = s[i:i + length]
            if _spec(ai) is not None:
                return ai
    return None


class Element:
    def __init__(self, ai, value, separator_missing=False):
        self.ai = ai
        self.value = value
        self.separator_missing = separator_missing
        info = ai_info(ai) or (ai, "", None)
        self.name = info[0]
        self.description = info[1]
        self._fixed = info[2]

    def display_name(self):
        if self.name in ("GTIN", "SERIAL", "KEY", "SG", "EXT"):
            return self.name
        return f"AI {self.ai}"

    def display_value(self):
        """Human-readable value; GS1 dates are rendered as DD.MM.YYYY."""
        return _format_element_value(self.ai, self.value)

    def display_label(self):
        """Chip/label text without duplicating 'AI' for generic elements."""
        if self.name in ("GTIN", "SERIAL", "KEY", "SG", "EXT"):
            return f"{self.name} (AI {self.ai})"
        return f"AI {self.ai}"


def _format_element_value(ai, value):
    spec = _spec(ai)
    if spec is None:
        return value
    date_specs = spec[7]
    if not date_specs:
        return value
    # Date fields with a single component, or the 7003/4324/4325 date+time
    # pair (the latter use yymmd0).
    if ai in ("7003", "4324", "4325") and len(value) == 10:
        temporal = [x for x in date_specs
                    if x[2] in _TEMPORAL_FORMATS]
        if len(temporal) >= 2:
            dpart = value[temporal[0][0]:temporal[0][0] + temporal[0][1]]
            tpart = value[temporal[1][0]:temporal[1][0] + temporal[1][1]]
            d = format_gs1_date(dpart, 6)
            if d and len(tpart) == 4 and tpart.isdigit():
                return f"{d} {tpart[:2]}:{tpart[2:]}"
    first = next((x for x in date_specs if x[2] in _TEMPORAL_FORMATS), None)
    if first is None:
        return value
    off, length, fmt, _optional = first
    part = value[off:off + length]
    if fmt == "yymmd0" or fmt == "yymmdd":
        return format_gs1_date(part, 6) or value
    if fmt == "yyyymmdd" and len(part) == 8:
        year, month, day = part[:4], part[4:6], part[6:8]
        if year.isdigit() and month.isdigit() and day.isdigit():
            return f"{day}.{month}.{year}"
    return value


def parse(data):
    """Parse raw DataMatrix bytes into a list of Elements.

    `data` may be the raw bytes (with \\x1d GS separators) or the zxing HRI
    text like '(01)....(21)....'.
    """
    if data is None:
        return []
    if isinstance(data, bytes):
        s = data.decode("latin-1")
    else:
        s = str(data)
    if s.lstrip().startswith("(") and ")" in s:
        return _parse_hri(s)
    return _parse_raw(s)


def _parse_hri(s):
    """Parse '(01)000...(21)SER' without touching the values themselves."""
    elements = []
    i, n = 0, len(s)
    seps = "\x1c\x1d\x1e"
    while i < n:
        j = s.find("(", i)
        if j < 0:
            break
        k = s.find(")", j + 1)
        if k < 0:
            break
        ai = s[j + 1:k].strip()
        nxt = s.find("(", k + 1)
        value = s[k + 1:nxt if nxt >= 0 else n].rstrip(seps)
        if ai:
            elements.append(Element(ai, value))
        i = nxt if nxt >= 0 else n
    return elements


def _parse_raw(s):
    """Parse raw GS1 data (AIs back to back, GS/FNC1 separated)."""
    elements = []
    i, n = 0, len(s)
    seps = "\x1c\x1d\x1e"
    while i < n:
        while i < n and s[i] in seps:
            i += 1
        if i >= n:
            break
        ai = _match_ai(s, i)
        if ai is None:
            # Unknown AI: assume the usual 2-digit prefix, but only if the
            # data at least starts with digits (otherwise stop parsing).
            if i + 2 <= n and s[i:i + 2].isdigit():
                ai = s[i:i + 2]
            else:
                break
        i += len(ai)
        spec = _spec(ai)
        fixed = spec[2] if spec else None
        sep_required = bool(spec[5]) if spec else True
        missing_sep = False
        if fixed is not None:
            value = s[i:i + fixed]
            i += len(value)
            if sep_required and i < n and s[i] not in seps:
                missing_sep = True
        else:
            # Variable-length field: a GS/FNC1 separator is authoritative.
            # Without one (typically the last field), look for the next
            # known AI, but never end the value before its first character.
            sep = i
            while sep < n and s[sep] not in seps:
                sep += 1
            if sep < n:
                value = s[i:sep]
                i = sep
            else:
                j = i
                while j < n:
                    if j > i and _match_ai(s, j) is not None:
                        break
                    j += 1
                value = s[i:j]
                i = j
                if j < n:
                    missing_sep = True
        elements.append(Element(ai, value, separator_missing=missing_sep))
    return elements


def _mod10_check_digit(digits):
    """GS1 mod-10 check digit over the payload digits (excluding the check)."""
    total = 0
    weight = 3
    for ch in reversed(digits):
        total += int(ch) * weight
        weight = 1 if weight == 3 else 3
    return (10 - total % 10) % 10


def _valid_check_digit(digits):
    if not digits.isdigit() or len(digits) < 2:
        return False
    return int(digits[-1]) == _mod10_check_digit(digits[:-1])


def is_gs1(data, elements=None, specials=None, symbology_id=""):
    """Best-effort GS1 DataMatrix detection for callers without FNC1 info.

    When the caller has codeword/leading-FNC1 information, use it first
    (see ``verifier._analyze_one``). This heuristic remains as a fallback:
    a GS/FNC1 separator in the raw bytes or the ``<GS>`` marker, or a valid
    GTIN/SSCC/ITIP/GSRN at the start.
    """
    if symbology_id.startswith("]d2"):
        return True
    if isinstance(specials, dict) and "leading" in specials:
        return specials.get("leading") == "FNC1"
    if data is None:
        return False
    if isinstance(data, bytes):
        raw = data
        text = data.decode("latin-1")
    else:
        text = str(data)
        raw = text.encode("latin-1", "ignore")
    if b"\x1d" in raw or "\x1d" in text or "<GS>" in text:
        return True
    if elements is None:
        elements = parse(data)
    if not elements:
        return False
    first = elements[0]
    if first.ai in ("01", "02", "03"):
        return len(first.value) == 14 and _valid_check_digit(first.value)
    if first.ai == "00":
        return len(first.value) == 18 and _valid_check_digit(first.value)
    if first.ai in ("8006", "8017", "8018", "8026"):
        return len(first.value) == 18 and _valid_check_digit(first.value)
    return False


def _num_ai_in_range(ai, lo, hi):
    if not (ai.isdigit() and lo.isdigit() and hi.isdigit()):
        return False
    if len(ai) != len(lo) or len(lo) != len(hi):
        return False
    return int(lo) <= int(ai) <= int(hi)


_TEMPORAL_FORMATS = {
    "yymmd0", "yymmdd", "yyyymmdd", "hhmm", "yymmddhh", "mmoptss",
}
_OTHER_CHECKED_FORMATS = {"iso4217", "iso3166", "pieceoftotal"}


def _date_warnings(el, spec):
    """Validate temporal / currency / country / piece-of-total components.

    Only explicitly recognised formats are checked here; all other component
    formats (pcenc, iban, yesno, ...) are covered by the full-value regex.
    Optional and absent trailing components are skipped instead of raising a
    false "некорректная дата".
    """
    warnings = []
    for off, length, fmt, optional in spec[7]:
        if fmt not in _TEMPORAL_FORMATS and fmt not in _OTHER_CHECKED_FORMATS:
            continue
        part = el.value[off:off + length]
        if not part:
            if optional:
                continue
            warnings.append(f"AI {el.ai}: некорректная дата/время {el.value}")
            break
        if fmt == "yymmd0" or fmt == "yymmdd":
            if len(part) != 6 or not part.isdigit():
                warnings.append(f"AI {el.ai}: некорректная дата/время {el.value}")
                break
            problem = _date_problem(part, 6)
            if problem:
                warnings.append(f"AI {el.ai}: {problem}")
                break
        elif fmt == "yyyymmdd":
            if len(part) != 8 or not part.isdigit():
                warnings.append(f"AI {el.ai}: некорректная дата/время {part}")
                break
            year, month, day = int(part[:4]), int(part[4:6]), int(part[6:8])
            if not 1 <= month <= 12 or not 0 <= day <= _days_in_month(year, month):
                warnings.append(f"AI {el.ai}: некорректная дата {part}")
                break
        elif fmt == "hhmm":
            if len(part) != 4 or not part.isdigit():
                warnings.append(f"AI {el.ai}: некорректное время {part}")
                break
            hh, mi = int(part[:2]), int(part[2:4])
            if hh > 23 or mi > 59:
                warnings.append(f"AI {el.ai}: некорректное время {part}")
                break
        elif fmt == "yymmddhh":
            if len(part) != 8 or not part.isdigit():
                warnings.append(f"AI {el.ai}: некорректная дата/время {part}")
                break
            problem = _date_problem(part[:6], 6)
            if problem or int(part[6:8]) > 23:
                warnings.append(f"AI {el.ai}: некорректная дата/время {part}")
                break
        elif fmt == "mmoptss":
            if not part.isdigit() or len(part) not in (2, 4):
                warnings.append(f"AI {el.ai}: некорректное время {part}")
                break
            mi = int(part[:2])
            ss = int(part[2:4]) if len(part) == 4 else 0
            if mi > 59 or ss > 59:
                warnings.append(f"AI {el.ai}: некорректное время {part}")
                break
        elif fmt == "iso4217":
            if not (part.isdigit() and 8 <= int(part) <= 999):
                warnings.append(f"AI {el.ai}: некорректный код валюты {part}")
                break
        elif fmt == "iso3166":
            if part.isdigit() and not 1 <= int(part) <= 999:
                warnings.append(f"AI {el.ai}: некорректный код страны {part}")
                break
        elif fmt == "pieceoftotal":
            if part.isdigit() and len(part) == 4:
                piece, total = int(part[:2]), int(part[2:])
                if total == 0 or piece == 0 or piece > total:
                    warnings.append(f"AI {el.ai}: некорректная часть {part}")
                    break
    if el.ai in ("15", "16", "17") and not warnings:
        expiry = _expiry_warning(el)
        if expiry:
            warnings.append(expiry)
    return warnings


def validate(elements):
    """Return Russian warnings for parsed GS1 elements.

    Checks unknown AIs, length/format character set, check digits, dates,
    separator requirements, excluded/required AI combinations and expiry
    dates. An empty list means no problems found.
    """
    warnings = []
    present = [el.ai for el in elements]

    for el in elements:
        spec = _spec(el.ai)
        if spec is None:
            warnings.append(f"Неизвестный AI {el.ai}")
            continue
        fixed = spec[2]
        min_len, max_len = spec[3], spec[4]
        if not el.value:
            warnings.append(f"AI {el.ai}: пустое значение")
            continue
        if fixed is not None:
            if len(el.value) != fixed:
                warnings.append(
                    f"AI {el.ai}: ожидается {fixed} символов, "
                    f"получено {len(el.value)}")
                continue
        elif not (min_len <= len(el.value) <= max_len):
            warnings.append(
                f"AI {el.ai}: длина {len(el.value)} вне допустимого "
                f"диапазона {min_len}..{max_len}")
            continue
        item_warnings = []
        if spec[7] and any(x[2] in _TEMPORAL_FORMATS or
                            x[2] in _OTHER_CHECKED_FORMATS
                            for x in spec[7]):
            item_warnings.extend(_date_warnings(el, spec))
        regex = _ai_regex(el.ai)
        if (regex is not None and not item_warnings
                and regex.fullmatch(el.value) is None):
            item_warnings.append(f"AI {el.ai}: неверный формат значения")
        for off, length in spec[6]:
            part = el.value[off:off + length]
            if len(part) == length and part.isdigit():
                if not _valid_check_digit(part):
                    if el.ai in ("01", "02", "03"):
                        label = "GTIN"
                    elif el.ai == "00":
                        label = "SSCC"
                    else:
                        label = f"AI {el.ai}"
                    item_warnings.append(
                        f"AI {el.ai}: неверная контрольная цифра {label}")
        warnings.extend(item_warnings)
        if el.separator_missing and spec[5]:
            warnings.append(
                f"AI {el.ai}: отсутствует разделитель FNC1 после поля")

    # Cross-AI excludes and simple requires checks (the full GS1 dependency
    # grammar is broader; this catches the common invalid combinations).
    warned_pairs = set()
    for el in elements:
        spec = _spec(el.ai)
        if spec is None:
            continue
        for lo, hi in spec[10]:
            for other in present:
                if other == el.ai:
                    continue
                if lo == hi and other == lo:
                    key = (el.ai, other)
                    if key not in warned_pairs:
                        warned_pairs.add(key)
                        warnings.append(
                            f"AI {el.ai}: несовместим с AI {other}")
                elif lo != hi and _num_ai_in_range(other, lo, hi):
                    key = (el.ai, other)
                    if key not in warned_pairs:
                        warned_pairs.add(key)
                        warnings.append(
                            f"AI {el.ai}: несовместим с AI {other}")
        req = spec[9]
        if req:
            req_ok = False
            for need in req:
                if "-" in need:
                    lo, hi = need.split("-", 1)
                    if any(_num_ai_in_range(ai, lo, hi) for ai in present):
                        req_ok = True
                        break
                elif need in present:
                    req_ok = True
                    break
            if not req_ok:
                warnings.append(
                    f"AI {el.ai}: требуется один из AI {', '.join(req)}")

    return warnings


def _days_in_month(year, month):
    if month == 2:
        return 29 if _is_leap(year) else 28
    return [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]


def _date_parts(value, length):
    """(year, month, day, hour, minute) or None.

    GS1 allows DD=00 to mean "the last day of the month" for date fields.
    """
    if not value.isdigit() or len(value) != length:
        return None
    if length == 8:
        year, month, day = int(value[0:4]), int(value[4:6]), int(value[6:8])
        if not 1 <= month <= 12:
            return None
        if not 0 <= day <= _days_in_month(year, month):
            return None
        return year, month, day, 0, 0
    yy, mm, dd = int(value[0:2]), int(value[2:4]), int(value[4:6])
    if not 1 <= mm <= 12:
        return None
    year = 2000 + yy if yy < 50 else 1900 + yy
    days = _days_in_month(year, mm)
    if not 0 <= dd <= days:
        return None
    hour = minute = 0
    if length == 10:
        hour, minute = int(value[6:8]), int(value[8:10])
        if hour > 23 or minute > 59:
            return None
    return year, mm, dd, hour, minute


def _date_problem(value, length):
    """Return a Russian description if a GS1 date/time value is invalid."""
    if not value.isdigit() or len(value) != length:
        return None  # length is reported separately
    if length == 8:
        year, month, day = int(value[0:4]), int(value[4:6]), int(value[6:8])
        if not 1 <= month <= 12:
            return f"некорректный месяц в дате {value}"
        if not 0 <= day <= _days_in_month(year, month):
            return f"некорректный день в дате {value}"
        return None
    yy, mm, dd = int(value[0:2]), int(value[2:4]), int(value[4:6])
    if not 1 <= mm <= 12:
        return f"некорректный месяц в дате {value}"
    year = 2000 + yy if yy < 50 else 1900 + yy
    if not 0 <= dd <= _days_in_month(year, mm):
        return f"некорректный день в дате {value}"
    if length == 10:
        hh, mi = int(value[6:8]), int(value[8:10])
        if hh > 23 or mi > 59:
            return f"некорректное время в {value}"
    return None


def format_gs1_date(value, length):
    """'251231' -> '31.12.2025'; '2512312359' -> '31.12.2025 23:59'."""
    parts = _date_parts(value, length)
    if parts is None:
        return None
    year, month, day, hour, minute = parts
    if day == 0:
        day = _days_in_month(year, month)
    text = f"{day:02d}.{month:02d}.{year:04d}"
    if length == 10:
        text += f" {hour:02d}:{minute:02d}"
    return text


def _expiry_warning(el):
    """Warn when a best-before/sell-by/expiry date is past or imminent."""
    if len(el.value) != 6:
        return None
    parts = _date_parts(el.value, 6)
    if parts is None:
        return None
    year, month, day, _hour, _minute = parts
    if day == 0:
        day = _days_in_month(year, month)
    try:
        expiry = datetime.date(year, month, day)
    except ValueError:
        return None
    today = datetime.date.today()
    shown = format_gs1_date(el.value, 6) or el.value
    if expiry < today:
        return f"AI {el.ai}: срок истёк ({shown})"
    if (expiry - today).days <= 30:
        return f"AI {el.ai}: истекает {shown}"
    return None


def _is_leap(year):
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
