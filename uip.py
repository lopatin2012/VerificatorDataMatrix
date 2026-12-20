"""Batch-accounting (УИП) code parser.

Local batch identifiers used by the party-accounting workflow are plain
digit strings:

    GTIN(14) + YYMMDD(6) + batch(up to 12)   -> 20..32 characters

Example: ``04601751029980260724143620000000``
(GTIN 04601751029980, produced 2026-07-24, batch 143620000000).

The value is not AI-formatted GS1, so it must not be parsed as one; the
optional web toggle only decides whether the breakdown is shown.
"""
import datetime

from gs1 import _mod10_check_digit

UIP_MIN_LEN = 20
UIP_MAX_LEN = 32


def _production_date(yymmdd):
    """Parse YYMMDD as a 20xx date; None for impossible dates."""
    if len(yymmdd) != 6 or not yymmdd.isdigit():
        return None
    try:
        return datetime.date(2000 + int(yymmdd[0:2]),
                             int(yymmdd[2:4]),
                             int(yymmdd[4:6]))
    except ValueError:
        return None


def parse_uip(text):
    """Return the УИП breakdown for a batch code, or None.

    The first 20 characters must be digits (GTIN + date), the rest is the
    batch number (``0000-2635798`` in the Natura variant, hence not forced
    to digits). A wrong GTIN check digit does not hide the breakdown; it is
    reported in ``warnings``.
    """
    if not text:
        return None
    value = str(text).strip()
    if not UIP_MIN_LEN <= len(value) <= UIP_MAX_LEN:
        return None
    if not value[:UIP_MIN_LEN].isdigit():
        return None
    gtin = value[:14]
    date_raw = value[14:20]
    date = _production_date(date_raw)
    if date is None:
        return None
    warnings = []
    if int(gtin[-1]) != _mod10_check_digit(gtin[:-1]):
        warnings.append("Контрольная цифра GTIN не сходится")
    return {
        "gtin": gtin,
        "date": date_raw,
        "date_text": date.strftime("%d.%m.%Y"),
        "batch": value[20:],
        "warnings": warnings,
    }
