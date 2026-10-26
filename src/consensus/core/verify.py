"""Provenance checks for LLM output (spec §4.9). Quotes must be in the page; numbers must come from the evidence.

Number rules (unverified_numbers):
  * identifiers are removed first (strip_refs): citations [e3] / [12], 6-digit stock codes, ISO dates, Chinese
    dates (2026年10月26日), years with A/E suffix (2026E), quarter / half tokens (Q3, 2026Q3, 1H26, H1), index names
    with numbers (沪深300, 中证500, 中证1000, 上证50, 科创50, 创业板50), markdown list markers ("1. ").
  * integers 1990..2100 are treated as years and ignored.
  * comparison is SIGNED: "-3.0%" matches -0.03, "3.0%" does not. Prompts must ask the model to write changes
    with an explicit sign (+5.2% / -3.0%).
  * "x%" matches an allowed value a when x == a*100 (fractions stored as 0.052) or x == a (already in percent).
  * rounding to the printed precision is allowed (6.18 matches 6.183).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

_PUNCT = re.compile(r"[\s　，。、；：？！“”‘’（）()《》【】\[\]{}<>,.;:?!\"'`~·…—\-_/\\|%％]+")
_NUM = re.compile(r"(?<![0-9A-Za-z.])([-+−]?)(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(\s*[%％])?")
_REFS = [
    re.compile(r"\[(?:e\d+|\d+)\]"),  # citations
    re.compile(r"(?<!\d)\d{6}(?:\.(?:SH|SZ|BJ))?(?!\d)"),  # stock codes
    re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?"),  # ISO dates
    re.compile(r"\d{4}\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?"),  # Chinese dates / years
    re.compile(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]"),
    re.compile(r"(?<!\d)(?:19|20)\d{2}[AE](?![A-Za-z])"),  # 2026E
    re.compile(r"(?<!\d)\d{2}[AE](?![A-Za-z\d])"),  # 26E
    re.compile(r"(?:(?:19|20)?\d{2})?\s*[QH][1-4](?!\d)|[1-4][QH](?:\d{2})?(?!\d)"),  # Q3, 2026Q3, H1, 1H26
    re.compile(r"(?:沪深|中证|上证|深证|科创|创业板|国证)\s*\d{2,4}"),  # index names
    re.compile(r"(?m)^\s*\d+[.、)]\s"),  # list markers
]


def normalize(text: str) -> str:
    return _PUNCT.sub("", unicodedata.normalize("NFKC", text or ""))


def quote_in_page(quote: str, page_text: str) -> bool:
    q = normalize(quote)
    return bool(q) and q in normalize(page_text)


def strip_refs(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    for rx in _REFS:
        t = rx.sub(" ", t)
    return t


def _tokens(text: str) -> list[tuple[Decimal, bool]]:
    """(signed value, is_percent) for every number in text (after NFKC)."""
    out = []
    for sign, body, pct in _NUM.findall(unicodedata.normalize("NFKC", text or "")):
        try:
            v = Decimal(body.replace(",", ""))
        except InvalidOperation:
            continue
        out.append((-v if sign in ("-", "−") else v, bool(pct)))
    return out


def numbers_in(text: str) -> list[Decimal]:
    return [v for v, _ in _tokens(text)]


def _places(n: Decimal) -> int:
    exp = n.as_tuple().exponent
    return max(0, -exp) if isinstance(exp, int) else 0


def _match(n: Decimal, a: Decimal) -> bool:
    """Signed match allowing rounding to n's printed precision."""
    if n == a:
        return True
    q = Decimal(1).scaleb(-_places(n))
    try:
        return a.quantize(q) == n
    except InvalidOperation:
        return False


def number_in_text(value: Decimal, text: str, factors: Iterable[Decimal] = (Decimal(1),)) -> bool:
    """True if value (divided by a unit factor, e.g. 0.01 when the page prints 百万元 and value is 亿元) appears in
    text (thousand separators and rounding to the printed precision allowed; sign must match)."""
    nums = numbers_in(text)
    for f in factors:
        target = value / f if f else value
        if any(_match(n, target) for n in nums):
            return True
    return False


def unverified_numbers(draft: str, allowed: set[Decimal]) -> list[str]:
    """Numbers in draft (after strip_refs) that match no allowed value. Returns them as printed (with % if any)."""
    bad = []
    for n, is_pct in _tokens(strip_refs(draft)):
        if n == n.to_integral_value() and 1990 <= n <= 2100 and not is_pct:
            continue
        cands = allowed | ({a * 100 for a in allowed} if is_pct else set())
        if not any(_match(n, a) for a in cands):
            bad.append(f"{n}%" if is_pct else str(n))
    return bad


def allowed_from(*texts: str) -> set[Decimal]:
    """All numbers appearing in evidence texts (helper for QA)."""
    out: set[Decimal] = set()
    for t in texts:
        out.update(numbers_in(t))
    return out
