"""Compare the first API snapshot with the delivered final report value."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from accuracy.catalog import FIELD_BY_KEY

EMPTY_TOKENS = {"", "no data", "null", "-", "n/a", "na"}
DAY = timedelta(days=1)


def is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, list):
        return all(is_empty(item) for item in value) if value else True
    return str(value).strip().lower() in EMPTY_TOKENS


def display_value(value: Any) -> str:
    if is_empty(value):
        return "No Data"
    if isinstance(value, list):
        parts = [str(item).strip() for item in value if not is_empty(item)]
        return ", ".join(parts) if parts else "No Data"
    return str(value)


def canonicalize(value: Any) -> str:
    original = "" if value is None else str(value)
    text = original.replace("\ufffd", " ")
    text = re.sub(r"[\u200b-\u200d\ufeff]", "", text)
    text = re.sub(r"[^a-zA-Z0-9]+", "", text).lower()
    if not text and original.strip():
        return original.strip().lower()
    return text


def normalize_scalar(report_key: str, value: Any) -> str:
    if is_empty(value):
        return ""
    key = report_key.lower()
    text = str(value).strip()
    low = text.lower()
    if key in {"pagehealthcheckcontentaccessibilty", "pagehealthcheckcontentaccessibility"}:
        compact = re.sub(r"[_\-\s]+", "", low)
        if compact in {"contentacessible", "contentaccessible", "yes", "true", "1"}:
            return "yes"
        if compact in {"contentinacessible", "contentinaccessible", "no", "false", "0"}:
            return "no"
    if key == "missingpolicylinks":
        if text in {"1"} or low in {"yes", "true"}:
            return "yes"
        if text in {"0"} or low in {"no", "false"}:
            return "no"
    if key == "merchantintelligencerating" and re.fullmatch(r"0(?:\.0+)?", text):
        return ""
    if key == "currenciesfoundonwebsite":
        mapped = (
            text.replace("₹", "INR")
            .replace("$", "USD")
            .replace("€", "EUR")
            .replace("£", "GBP")
        )
        parts = sorted({part.strip().upper() for part in re.split(r"[,/|]+", mapped) if part.strip()})
        return ",".join(parts)
    if key in {"discoveredSocialUrls".lower(), "discoveredsocialurls"}:
        parts = value if isinstance(value, list) else re.split(r"[,;\n|]+", text)
        return ",".join(sorted({canonicalize(part) for part in parts if canonicalize(part)}))
    if key.endswith("loadingtime") or key.endswith("successrate"):
        numeric = text.replace("%", "").replace(",", "")
        if re.fullmatch(r"-?\d+(\.\d+)?", numeric):
            return str(float(numeric)).rstrip("0").rstrip(".")
    if low in {"true", "yes", "1"}:
        return "yes"
    if low in {"false", "no", "0"}:
        return "no"
    if re.fullmatch(r"-?\d+(\.\d+)?%?", text.replace(",", "")):
        return str(float(text.replace("%", "").replace(",", ""))).rstrip("0").rstrip(".")
    return canonicalize(text)


def values_match(report_key: str, left: Any, right: Any) -> bool:
    if normalize_scalar(report_key, left) == normalize_scalar(report_key, right):
        return True
    if is_empty(left) and is_empty(right):
        return True
    left_low = str(left or "").strip().lower()
    right_low = str(right or "").strip().lower()
    negative = {"", "no data", "no", "false", "n/a", "na", "-"}
    if left_low in negative and right_low in negative:
        return True
    if report_key in {"domainActivefor", "domainExpiringin"}:
        try:
            return abs(float(left) - float(right)) <= 1
        except (TypeError, ValueError):
            return False
    return False


def _parse_date(value: Any) -> datetime | None:
    if is_empty(value):
        return None
    text = str(value).strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _days_between(start: datetime, end: datetime) -> int:
    return max(0, (end.date() - start.date()).days)


def expected_derived(report_key: str, raw: dict, final: dict, as_of: datetime) -> str | None:
    source = {**raw, **{k: v for k, v in final.items() if not is_empty(v)}}
    if report_key == "domainRegistered":
        return "Yes" if _parse_date(source.get("domainRegistrationDate")) else "No"
    if report_key == "domainActivefor":
        registered = _parse_date(source.get("domainRegistrationDate"))
        return str(_days_between(registered, as_of)) if registered else None
    if report_key == "domainExpiringin":
        expiry = _parse_date(source.get("domainRegistrationExpiryDate"))
        return str(_days_between(as_of, expiry)) if expiry else None
    if report_key == "legalNameMatch":
        return "Yes" if values_match("legalNameScrapped", source.get("legalNameInput"), source.get("legalNameScrapped")) else "No"
    if report_key == "legalNameMatchPercentage":
        left = canonicalize(source.get("legalNameInput"))
        right = canonicalize(source.get("legalNameScrapped"))
        if not left or not right:
            return "0"
        shared = len(set(left) & set(right))
        return str(int(round(100 * shared / max(len(set(left) | set(right)), 1))))
    if report_key == "DBAMatch":
        return "Yes" if values_match("DBAScrapped", source.get("DBAInput"), source.get("DBAScrapped")) else "No"
    if report_key == "cityMatch":
        return "Yes" if values_match("cityScrapped", source.get("city"), source.get("cityScrapped")) else "No"
    if report_key == "mccCodeMatch":
        return "Yes" if values_match("productCategoryCode", source.get("mccCodeInput"), source.get("productCategoryCode")) else "No"
    if report_key == "upiMccMatch":
        return "Yes" if values_match("upiMccScrapped", source.get("UPIMCCinput"), source.get("upiMccScrapped")) else "No"
    if report_key == "PageLoadingTimeRisk":
        try:
            loading = float(str(source.get("pageHealthCheckPageLoadingTime") or "0").replace("s", ""))
        except ValueError:
            return None
        return "High" if loading >= 5 else "Low"
    return None


def compare_field(report_key: str, raw: dict, final: dict, as_of: datetime | None = None) -> dict:
    field = FIELD_BY_KEY[report_key]
    kind = "api" if field["kind"] == "api-auto-approved" else field["kind"]
    as_of = as_of or datetime.now(timezone.utc)
    raw_value = raw.get(report_key, "")
    final_value = final.get(report_key, "")
    expected = expected_derived(report_key, raw, final, as_of) if kind == "derived" else None

    if kind == "derived":
        if expected is not None and values_match(report_key, final_value, expected):
            outcome = "formula_ok"
        elif values_match(report_key, raw_value, final_value):
            outcome = "match"
        else:
            outcome = "formula_fail"
    elif values_match(report_key, raw_value, final_value):
        outcome = "match"
    elif is_empty(raw_value) and not is_empty(final_value):
        outcome = "miss"
    else:
        outcome = "error"

    changed = "NO" if values_match(report_key, raw_value, final_value) else "YES"
    accurate = outcome in {"match", "formula_ok"}
    return {
        "reportKey": report_key,
        "reportValue": field["label"],
        "category": field["category"],
        "fieldKind": field["kind"],
        "rawValue": display_value(raw_value),
        "finalValue": display_value(final_value),
        "expectedValue": display_value(expected) if expected is not None else None,
        "changed": changed,
        "outcome": outcome,
        "accurate": accurate,
    }


def hint_for(outcome: str, kind: str) -> str:
    if outcome == "match":
        return "First API and final report agree. This field is healthy."
    if outcome == "miss":
        return "API miss: the first snapshot was empty and the analyst later filled the final value."
    if outcome == "error":
        return "API mismatch: the delivered value differs from the first API snapshot."
    if outcome == "formula_ok":
        return "Auto-calc is correct. Any text change is usually calendar drift, not an extractor bug."
    if outcome == "formula_fail":
        return "Auto-calc failed. Check the formula and the source API field it depends on."
    if kind == "input":
        return "Input field changed after the first snapshot. This is client/analyst data, not an API prediction."
    return "Review the case and compare this field."


def pct(part: float, whole: float) -> float:
    if not whole:
        return 0.0
    return round((part / whole) * 100, 2)
