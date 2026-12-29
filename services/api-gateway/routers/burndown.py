# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Burn-down of one GryviaBudget: actual spend per day from usage records, and a straight-line forecast.

The sums follow the quota operator (pkg/spend): a record is prorated to the part of it inside the period.
The forecast is the operator's projection (average spend since the period started, carried to its end); it
is a different thing from the actual line and is returned separately. Enforcement is not touched here.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .uiutil import parse_ts

# A projection from less than a day of data swings too much to be worth showing.
MIN_FORECAST_ELAPSED = timedelta(days=1)


def period_bounds(period: Dict[str, Any], now: datetime) -> Optional[Tuple[datetime, datetime]]:
    """Half-open [start, end) like spend.PeriodFor (UTC, the operator's clock in a container)."""
    kind = str(period.get("type") or "monthly").lower()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if kind == "daily":
        return day, day + timedelta(days=1)
    if kind == "weekly":  # weeks start on Sunday
        start = day - timedelta(days=(day.weekday() + 1) % 7)
        return start, start + timedelta(days=7)
    if kind in ("monthly", "quarterly"):
        months = 1 if kind == "monthly" else 3
        first = day.month if months == 1 else (day.month - 1) // 3 * 3 + 1
        start = day.replace(month=first, day=1)
        after = first + months
        return start, start.replace(year=start.year + (after > 12), month=(after - 1) % 12 + 1)
    if kind in ("annual", "yearly"):
        start = day.replace(month=1, day=1)
        return start, start.replace(year=start.year + 1)
    if kind == "custom":
        start, end = parse_ts(period.get("startDate")), parse_ts(period.get("endDate"))
        if start is None or end is None:
            return None
        if len(str(period.get("endDate"))) == 10:
            end += timedelta(days=1)
        return (start, end) if end > start else None
    return None


def _spent_until(records: List[Tuple[datetime, datetime, float]], start: datetime, upto: datetime) -> float:
    total = 0.0
    for begin, end, value in records:
        if end <= begin:
            total += value if start <= begin < upto else 0.0
            continue
        overlap = (min(end, upto) - max(begin, start)).total_seconds()
        if overlap > 0:
            total += value * overlap / (end - begin).total_seconds()
    return total


def burndown(budget: Dict[str, Any], records: List[Dict[str, Any]], scope: Tuple[List[str], str],
             now: Optional[datetime] = None) -> Dict[str, Any]:
    """``records`` are every GryviaUsageRecord; ``scope`` is (namespaces, tenant) as budget.ScopeFor gives."""
    now = now or datetime.now(timezone.utc)
    spec = budget.get("spec") or {}
    limits = spec.get("limits") or {}
    out: Dict[str, Any] = {"name": (budget.get("metadata") or {}).get("name", ""), "available": False,
                           "unit": "USD", "limit": None, "points": [], "forecast": None}

    def unavailable(reason: str) -> Dict[str, Any]:
        out["reason"] = reason
        return out

    cost_limit, hour_limit = limits.get("costUSD") or 0, limits.get("gpuHours") or 0
    if cost_limit <= 0 and hour_limit <= 0:
        return unavailable("this budget has no cost or GPU-hour limit")
    field = "cost" if cost_limit > 0 else "gpuHours"
    out["unit"] = "USD" if cost_limit > 0 else "GPU-h"
    out["limit"] = limit = float(cost_limit or hour_limit)
    bounds = period_bounds(spec.get("period") or {}, now)
    if bounds is None:
        return unavailable("this budget's period is not valid")
    start, end = bounds
    out["periodStart"], out["periodEnd"] = start.isoformat(), end.isoformat()
    if (budget.get("status") or {}).get("usage") is None:
        return unavailable("the quota operator has not reported usage for this budget")
    if now < start:
        return unavailable("the period has not started")

    namespaces, tenant = scope
    mine: List[Tuple[datetime, datetime, float]] = []
    for r in records:
        s, meta = r.get("spec") or {}, r.get("metadata") or {}
        owner = s.get("tenant") or (meta.get("labels") or {}).get("gryvia.io/tenant")
        if meta.get("namespace") not in namespaces and not (tenant and owner == tenant):
            continue
        begin = parse_ts(s.get("start"))
        if begin is None:
            continue
        finish = max(parse_ts(s.get("end")) or now, begin)
        overlap = (min(finish, end) - max(begin, start)).total_seconds() if finish != begin else 0
        in_period = start <= begin < end if finish == begin else overlap > 0
        if not in_period:
            continue
        if field == "cost" and str(s.get("currency") or "USD").upper() != "USD":
            return unavailable("usage is metered in a currency other than USD, so it cannot be set against a USD limit")
        mine.append((begin, finish, float(s.get(field) or 0)))

    upto = min(now, end)
    marks = [start]
    day = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    while day < upto:
        marks.append(day)
        day += timedelta(days=1)
    marks.append(upto)
    for t in marks:
        spent = _spent_until(mine, start, t)
        out["points"].append({"time": t.isoformat(), "spent": round(spent, 4), "remaining": round(limit - spent, 4)})
    out["available"] = True
    out["spent"] = out["points"][-1]["spent"]

    elapsed = upto - start
    if now >= end:
        out["forecastReason"] = "the period is over"
    elif elapsed < MIN_FORECAST_ELAPSED:
        out["forecastReason"] = "less than one day of the period has passed"
    else:
        spent = _spent_until(mine, start, upto)
        rate = spent / elapsed.total_seconds()
        projected = rate * (end - start).total_seconds()
        exhausted = None
        if rate > 0 and spent < limit < projected:
            exhausted = (now + timedelta(seconds=(limit - spent) / rate)).isoformat()
        out["forecast"] = {
            "method": "average spend since the period started, carried to its end",
            "projected": round(projected, 4), "exhaustedAt": exhausted,
            "points": [{"time": upto.isoformat(), "remaining": round(limit - spent, 4)},
                       {"time": end.isoformat(), "remaining": round(limit - projected, 4)}],
        }
    return out
