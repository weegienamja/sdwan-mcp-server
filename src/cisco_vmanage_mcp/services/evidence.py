"""Validation shared by read-only Manager data consumers."""

from typing import Any

DEVICE_UUID_PATTERN = r"^[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,199}$"

PAGE_FLAGS = ("moreEntries", "hasMoreData", "hasMore", "moreData")


def more_pages(page: dict) -> bool:
    return any(str(page.get(k)).lower() in {"true", "1"} for k in PAGE_FLAGS)


def complete_rows(payload: Any) -> bool:
    """A successful HTTP response may contain malformed rows or just one page."""
    if not isinstance(payload, dict):
        return False
    page = payload.get("pageInfo")
    rows = payload.get("data")
    if page is not None:
        if not isinstance(page, dict) or more_pages(page):
            return False
        if any(str(page[k]).lower() not in {"false", "0"} for k in PAGE_FLAGS if k in page):
            return False
        if any(k in page for k in ("scrollId", "endId", "endID")) and not any(
            k in page for k in PAGE_FLAGS
        ):
            return False
        for key in ("total", "totalCount", "totalRecords"):
            if key in page and (not isinstance(rows, list) or parse_count(page[key]) != len(rows)):
                return False
    return isinstance(rows, list) and all(isinstance(row, dict) for row in rows)


def parse_count(value: Any) -> int | None:
    """Accept only non-negative integer counters and decimal strings."""
    if isinstance(value, str):
        value = value.strip()
        if value.isascii() and value.isdecimal() and len(value) <= 20:
            return int(value)
    if type(value) is int and value >= 0:
        return value
    return None


def parse_alarm_counts(rows: Any) -> dict[str, int]:
    """Normalize both Manager shapes without silently assuming malformed counts are zero."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("Missing alarm counts")
    counts: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict) or (count := parse_count(row.get("count"))) is None:
            raise ValueError("Invalid alarm count")
        if "severity" not in row and len(rows) == 1:
            cleared = parse_count(row.get("cleared_count", 0))
            if cleared is None:
                raise ValueError("Invalid cleared alarm count")
            return {"Total Active": count, "Total Cleared": cleared}
        severity = str(row.get("severity", "")).strip().capitalize()
        if severity not in {"Critical", "Major", "Medium", "Minor", "Warning", "Info"}:
            raise ValueError("Unrecognized alarm severity")
        if severity in counts:
            raise ValueError("Duplicate alarm severity")
        counts[severity] = count
    return counts


def severity_available(counts: dict[str, int]) -> bool:
    """A zero active total rules out critical alarms even without a breakdown."""
    return bool(counts) and not counts.get("Total Active", 0)


def rows_from(payload: Any) -> list[dict[str, Any]]:
    """Keep usable rows for partial displays. Check complete_rows before reporting success."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def active_alarm_rows(payload: Any) -> list[dict[str, Any]]:
    return [
        {**row, "severity": str(row.get("severity") or "Unknown").strip().capitalize()}
        for row in rows_from(payload)
        if str(row.get("cleared")).strip().lower() not in {"true", "1"}
        and str(row.get("active")).strip().lower() not in {"false", "0"}
    ]
