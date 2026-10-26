"""Provenance checks for LLM output (spec §4.9): quotes must be in the page, numbers must be in the evidence."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

_PUNCT = re.compile(r"[\s　，。、；：？！“”‘’（）()《》【】\[\]{}<>,.;:?!\"'`~·…—\-_/\\|%％]+")
_NUM = re.compile(r"(?<![\d.])[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\d.])[-+]?\d+(?:\.\d+)?")


def normalize(text: str) -> str:
    return _PUNCT.sub("", unicodedata.normalize("NFKC", text or ""))


def quote_in_page(quote: str, page_text: str) -> bool:
    q = normalize(quote)
    return bool(q) and q in normalize(page_text)


def numbers_in(text: str) -> list[Decimal]:
    out = []
    for m in _NUM.findall(unicodedata.normalize("NFKC", text or "")):
        try:
            out.append(Decimal(m.replace(",", "")))
        except InvalidOperation:
            continue
    return out


def _places(n: Decimal) -> int:
    exp = n.as_tuple().exponent
    return max(0, -exp) if isinstance(exp, int) else 0


def _close(a: Decimal, b: Decimal) -> bool:
    if a == b:
        return True
    scale = max(abs(a), abs(b), Decimal("1e-9"))
    return abs(a - b) / scale < Decimal("0.0005")


def number_in_text(value: Decimal, text: str, factors: Iterable[Decimal] = (Decimal(1),)) -> bool:
    """True if value (optionally divided by a unit factor, e.g. 1e-2 for 亿元 vs 百万元) appears in text,
    allowing thousand separators and rounding to the printed precision."""
    nums = numbers_in(text)
    for f in factors:
        target = value / f if f else value
        for n in nums:
            q = Decimal(1).scaleb(-_places(n))
            if _close(n, target) or target.quantize(q) == n:
                return True
    return False


def unverified_numbers(draft: str, allowed: set[Decimal]) -> list[str]:
    """Numbers in draft that do not match any allowed value (rounding to printed precision allowed).
    Years 1990-2100 and small ordinals (1-20 used in lists) are ignored."""
    bad = []
    for n in numbers_in(draft):
        if n == n.to_integral_value() and (1990 <= n <= 2100 or 0 <= n <= 20):
            continue
        q = Decimal(1).scaleb(-_places(n))
        if not any(_close(n, a) or a.quantize(q) == n or abs(a).quantize(q) == abs(n) for a in allowed):
            bad.append(str(n))
    return bad
