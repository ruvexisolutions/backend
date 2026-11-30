"""Timezone-aware reporting period and previous-period comparison calculations for S2-02."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional
from zoneinfo import ZoneInfo
from fastapi import HTTPException, status


DEFAULT_SALON_TIMEZONE = "Asia/Kolkata"
MAX_CUSTOM_RANGE_DAYS = 366


class PeriodType(str, Enum):
    TODAY = "today"
    YESTERDAY = "yesterday"
    THIS_WEEK = "this_week"
    LAST_WEEK = "last_week"
    THIS_MONTH = "this_month"
    LAST_MONTH = "last_month"
    CUSTOM = "custom"


@dataclass(frozen=True)
class ReportingPeriod:
    period_type: PeriodType
    start_date: str
    end_date: str
    previous_start_date: str
    previous_end_date: str
    current_start_utc: datetime
    current_end_utc: datetime
    previous_start_utc: datetime
    previous_end_utc: datetime
    timezone_name: str
    comparison_label: str


def _to_naive_utc(dt_local: datetime) -> datetime:
    return dt_local.astimezone(timezone.utc).replace(tzinfo=None)


def resolve_reporting_period(
    period_type: PeriodType,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    tz_name: str = DEFAULT_SALON_TIMEZONE,
    now_utc: Optional[datetime] = None,
) -> ReportingPeriod:
    """
    Resolves exact current and equivalent previous comparison boundaries
    in salon-local timezone (default Asia/Kolkata) converted to naive UTC.
    """
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_SALON_TIMEZONE)
        tz_name = DEFAULT_SALON_TIMEZONE

    ref_utc = now_utc or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    now_local = ref_utc.astimezone(tz)
    today_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)

    if period_type == PeriodType.TODAY:
        cur_start = today_start
        cur_end = today_start + timedelta(days=1)
        prev_start = cur_start - timedelta(days=1)
        prev_end = cur_start
    elif period_type == PeriodType.YESTERDAY:
        cur_end = today_start
        cur_start = today_start - timedelta(days=1)
        prev_start = cur_start - timedelta(days=1)
        prev_end = cur_start
    elif period_type == PeriodType.THIS_WEEK:
        cur_start = today_start - timedelta(days=today_start.weekday())
        cur_end = cur_start + timedelta(days=7)
        prev_start = cur_start - timedelta(days=7)
        prev_end = cur_start
    elif period_type == PeriodType.LAST_WEEK:
        this_week_start = today_start - timedelta(days=today_start.weekday())
        cur_end = this_week_start
        cur_start = this_week_start - timedelta(days=7)
        prev_start = cur_start - timedelta(days=7)
        prev_end = cur_start
    elif period_type == PeriodType.THIS_MONTH:
        cur_start = today_start.replace(day=1)
        if cur_start.month == 12:
            cur_end = cur_start.replace(year=cur_start.year + 1, month=1)
        else:
            cur_end = cur_start.replace(month=cur_start.month + 1)
        prev_end = cur_start
        prev_month_last = cur_start - timedelta(days=1)
        prev_start = prev_month_last.replace(day=1)
    elif period_type == PeriodType.LAST_MONTH:
        this_month_start = today_start.replace(day=1)
        cur_end = this_month_start
        cur_start = (this_month_start - timedelta(days=1)).replace(day=1)
        prev_end = cur_start
        prev_start = (cur_start - timedelta(days=1)).replace(day=1)
    else:
        if not start_date or not end_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Both startDate and endDate (YYYY-MM-DD) are required for custom period.",
            )
        try:
            s_d = datetime.strptime(start_date.strip(), "%Y-%m-%d").replace(tzinfo=tz)
            e_d = datetime.strptime(end_date.strip(), "%Y-%m-%d").replace(tzinfo=tz)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid date format. Expected YYYY-MM-DD.",
            )
        if e_d < s_d:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="endDate must be on or after startDate.",
            )
        span_days = (e_d - s_d).days + 1
        if span_days > MAX_CUSTOM_RANGE_DAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Custom date range cannot exceed {MAX_CUSTOM_RANGE_DAYS} days.",
            )
        cur_start = s_d
        cur_end = e_d + timedelta(days=1)
        prev_end = cur_start
        prev_start = cur_start - timedelta(days=span_days)

    cur_start_str = cur_start.strftime("%Y-%m-%d")
    cur_end_str = (cur_end - timedelta(days=1)).strftime("%Y-%m-%d")
    prev_start_str = prev_start.strftime("%Y-%m-%d")
    prev_end_str = (prev_end - timedelta(days=1)).strftime("%Y-%m-%d")

    return ReportingPeriod(
        period_type=period_type,
        start_date=cur_start_str,
        end_date=cur_end_str,
        previous_start_date=prev_start_str,
        previous_end_date=prev_end_str,
        current_start_utc=_to_naive_utc(cur_start),
        current_end_utc=_to_naive_utc(cur_end),
        previous_start_utc=_to_naive_utc(prev_start),
        previous_end_utc=_to_naive_utc(prev_end),
        timezone_name=tz_name,
        comparison_label=f"{cur_start_str}..{cur_end_str} vs {prev_start_str}..{prev_end_str}",
    )
