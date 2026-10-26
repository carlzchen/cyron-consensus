"""LLM extraction and provenance verification (spec §4.8 step 3 / §4.9, README §2).

The prompt (``prompts/extract.v1.md``) is the system message; the user message lists the allowed theme codes and the
report text of the first pages, delimited by ``<<<REPORT`` / ``REPORT>>>``. Every quote is checked against the page it
claims (``core.verify.quote_in_page``); the target price must appear on its page (``core.verify.number_in_text``);
themes must be codes from ``contracts/rulesets/themes.yaml``; a rating that is not in its page is dropped. Output
that cannot be verified is either dropped or kept with ``verified=False`` (points / mentions), and an issue is
recorded. Numbers are never invented by this module: parsing the table is T06's job, the LLM only falls back when the
table parser finds nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from consensus.core import llm, ratings
from consensus.core.types import Analyst, ParsedDocument
from consensus.core.verify import number_in_text, quote_in_page

PROMPT_VERSION = "extract.v1"
FALLBACK_PROMPT_VERSION = "forecast_fallback.v1"
PROMPT_DIR = Path(__file__).with_name("prompts")
THEMES_FILE = Path(__file__).resolve().parents[3] / "contracts" / "rulesets" / "themes.yaml"
MAX_PAGES = 6
MAX_POINTS = 12
MAX_MENTIONS = 30
SAC_NO = re.compile(r"^S\d{12}$")

ISSUE_CODES = frozenset(
    {
        "number_not_found",
        "quote_not_found",
        "unit_unknown",
        "table_not_found",
        "schema_invalid",
        "em_mismatch",
    }
)


@dataclass
class Issue:
    """One row of ``extraction_issues`` (data-model.md#extraction_issues)."""

    field: str
    issue: str
    detail: str = ""


@dataclass
class VerifiedPoint:
    kind: str
    text: str
    quote: str
    page: int
    verified: bool


@dataclass
class VerifiedMention:
    name: str
    relation: str
    quote: str
    page: int
    verified: bool
    linked_code: str | None = None


@dataclass
class ForecastCandidate:
    """A forecast ready to be persisted (value in 亿元 for revenue / net_profit, 元/股 for eps)."""

    metric: str
    fiscal_year: int
    value: Decimal
    page: int | None = None
    unit_raw: str | None = None
    method: str = "llm"


@dataclass
class Extraction:
    rating_raw: str | None = None
    rating_norm: int | None = None
    target_price: Decimal | None = None
    points: list[VerifiedPoint] = field(default_factory=list)
    mentions: list[VerifiedMention] = field(default_factory=list)
    themes: list[str] = field(default_factory=list)
    analysts: list[Analyst] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@lru_cache(maxsize=4)
def load_prompt(name: str = PROMPT_VERSION) -> str:
    return (PROMPT_DIR / f"{name}.md").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def theme_options() -> tuple[tuple[str, str], ...]:
    data = yaml.safe_load(THEMES_FILE.read_text(encoding="utf-8"))
    return tuple((str(t["code"]), str(t["name"])) for t in data["themes"])


def allowed_theme_codes() -> frozenset[str]:
    return frozenset(code for code, _ in theme_options())


def pages_by_number(doc: ParsedDocument) -> dict[int, str]:
    return {int(p.page): p.text for p in doc.pages}


def report_text(doc: ParsedDocument, max_pages: int = MAX_PAGES) -> str:
    """The first ``max_pages`` pages with ``[第N页]`` markers (the only pages the model may cite)."""
    pages = sorted(doc.pages, key=lambda p: p.page)[:max_pages]
    return "\n".join(f"[第{p.page}页]\n{p.text}" for p in pages)


def _theme_lines() -> str:
    return "\n".join(f"- {code}: {name}" for code, name in theme_options())


def build_prompt(doc: ParsedDocument) -> tuple[str, str]:
    """(system, user) for ``report_extraction``. Report text is inside the explicit REPORT delimiters."""
    system = load_prompt(PROMPT_VERSION)
    user = (
        "可选主题代码（themes 只能使用下面列表里的 code）：\n"
        f"{_theme_lines()}\n\n"
        "报告原文（每页以 [第N页] 开头）：\n"
        "<<<REPORT\n"
        f"{report_text(doc)}\n"
        "REPORT>>>"
    )
    return system, user


def build_fallback_prompt(doc: ParsedDocument) -> tuple[str, str]:
    system = load_prompt(FALLBACK_PROMPT_VERSION)
    user = f"报告原文（每页以 [第N页] 开头）：\n<<<REPORT\n{report_text(doc)}\nREPORT>>>"
    return system, user


def extract(doc: ParsedDocument) -> Extraction:
    """Call the LLM and verify its output. Raises AppError(LLM_UNAVAILABLE / LLM_SCHEMA_INVALID)."""
    system, user = build_prompt(doc)
    data = llm.complete_json("report_extraction", system, user)
    return validate_extraction(data, doc, allowed_theme_codes())


def validate_extraction(
    data: dict[str, Any], doc: ParsedDocument, allowed_themes: set[str] | frozenset[str]
) -> Extraction:
    """Verify a (schema-valid) ``report_extraction`` object against the parsed pages."""
    pages = pages_by_number(doc)
    issues: list[Issue] = []
    out = Extraction(raw=dict(data))

    rating_raw = data.get("rating_raw")
    rating_page = data.get("rating_page")
    if rating_raw is not None:
        text = pages.get(int(rating_page)) if isinstance(rating_page, int) else None
        if text is None or not quote_in_page(str(rating_raw), text):
            issues.append(Issue("rating_raw", "quote_not_found", f"{rating_raw!r} not in page {rating_page}"))
        else:
            out.rating_raw = str(rating_raw)[:20]
            out.rating_norm = ratings.normalize_rating(out.rating_raw)

    target_raw = data.get("target_price")
    target_page = data.get("target_price_page")
    if target_raw is not None:
        try:
            target = Decimal(str(target_raw))
        except InvalidOperation:
            target = None
            issues.append(Issue("target_price", "number_not_found", f"invalid number {target_raw!r}"))
        if target is not None:
            text = pages.get(int(target_page)) if isinstance(target_page, int) else None
            if target <= 0 or text is None or not number_in_text(target, text):
                issues.append(
                    Issue(
                        "target_price",
                        "number_not_found",
                        f"{target_raw!r} not in page {target_page}",
                    )
                )
            else:
                out.target_price = target

    for idx, point in enumerate((data.get("points") or [])[:MAX_POINTS]):
        quote = str(point.get("quote", ""))
        text = pages.get(int(point["page"]))
        verified = text is not None and quote_in_page(quote, text)
        if not verified:
            issues.append(Issue(f"points[{idx}].quote", "quote_not_found", quote[:200]))
        out.points.append(
            VerifiedPoint(
                kind=str(point["kind"]),
                text=str(point["text"]),
                quote=quote,
                page=int(point["page"]),
                verified=verified,
            )
        )

    for idx, mention in enumerate((data.get("mentions") or [])[:MAX_MENTIONS]):
        quote = str(mention.get("quote", ""))
        text = pages.get(int(mention["page"]))
        verified = text is not None and quote_in_page(quote, text)
        if not verified:
            issues.append(Issue(f"mentions[{idx}].quote", "quote_not_found", quote[:200]))
        out.mentions.append(
            VerifiedMention(
                name=str(mention["name"]),
                relation=str(mention["relation"]),
                quote=quote,
                page=int(mention["page"]),
                verified=verified,
            )
        )

    seen: set[str] = set()
    for code in data.get("themes") or []:
        code = str(code)
        if code in allowed_themes and code not in seen:
            seen.add(code)
            out.themes.append(code)

    for analyst in data.get("analysts") or []:
        name = str(analyst.get("name", "")).strip()
        if not name:
            continue
        sac = analyst.get("sac_no")
        if sac is not None and not SAC_NO.match(str(sac)):
            issues.append(Issue(f"analyst.{name}.sac_no", "schema_invalid", f"invalid sac_no {sac!r}"))
            sac = None
        out.analysts.append(Analyst(name=name, sac_no=str(sac) if sac else None))

    out.issues.extend(issues)
    return out


# ----------------------------------------------------------------- fallback forecast extraction
# A printed value is converted to 亿元 (revenue / net_profit) or 元/股 (eps) by multiplying with the factor. The
# verification divides the canonical value by the same factor, i.e. compares the number as printed.
_UNIT_FACTOR = {
    "亿元": Decimal("1"),
    "百万元": Decimal("0.01"),
    "万元": Decimal("0.0001"),
    "元": Decimal("1e-8"),
    "元/股": Decimal("1e-8"),
}


def _unit_factor(metric: str, unit: str) -> Decimal | None:
    if metric == "eps" and unit in ("元", "元/股"):
        return Decimal("1")
    return _UNIT_FACTOR.get(unit)


def extract_forecast_fallback(doc: ParsedDocument) -> tuple[list[ForecastCandidate], list[Issue]]:
    """LLM fallback when the code table parser found nothing (README §1). Every value must pass number_in_text."""
    system, user = build_fallback_prompt(doc)
    data = llm.complete_json("forecast_fallback", system, user)
    pages = pages_by_number(doc)
    rows: list[ForecastCandidate] = []
    issues: list[Issue] = []
    seen: set[tuple[str, int]] = set()
    for item in data.get("forecasts") or []:
        metric = str(item["metric"])
        fiscal_year = int(item["fiscal_year"])
        unit = str(item["unit"])
        page = int(item["page"])
        field = f"forecast.{metric}.{fiscal_year}"
        if (metric, fiscal_year) in seen:
            continue
        try:
            printed = Decimal(str(item["value"]))
        except InvalidOperation:
            issues.append(Issue(field, "number_not_found", f"invalid value {item['value']!r}"))
            continue
        factor = _unit_factor(metric, unit)
        text = pages.get(page)
        if factor is None or text is None or not number_in_text(printed * factor, text, [factor]):
            issues.append(Issue(field, "number_not_found", f"{item['value']!r} {unit} not in page {page}"))
            continue
        seen.add((metric, fiscal_year))
        rows.append(
            ForecastCandidate(
                metric=metric,
                fiscal_year=fiscal_year,
                value=printed * factor,
                page=page,
                unit_raw=unit,
                method="llm",
            )
        )
    return rows, issues
