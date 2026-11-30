"""Deterministic S2-04 Appointment Intelligence Analytics Engine.

Strictly separates:
- Booking creation trends (AppointmentModel.created_at in salon-local date)
- Scheduled appointment demand (AppointmentModel.date)
- Completed, cancelled, rescheduled, confirmed no-show, and unknown outcomes.

Never classifies past uncompleted appointments as no-shows.
Never double-counts rescheduled rows in active scheduled demand.
Never sends customer PII or raw appointment notes to AI providers.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.models import (
    AppointmentModel,
    BranchModel,
    SalonModel,
    StaffModel,
)
from app.services.appointment_intelligence.config import (
    CANCELLED_STATUSES,
    COMPLETED_STATUSES,
    CONFIRMED_STATUSES,
    EXCLUDED_FROM_DEMAND_STATUSES,
    IN_PROGRESS_STATUSES,
    NO_SHOW_STATUSES,
    PENDING_STATUSES,
    RESCHEDULED_STATUSES,
)
from app.services.appointment_intelligence.schemas import (
    AppointmentDataQualityInfo,
    AppointmentMetricMeta,
    AppointmentOverviewSummary,
    BranchAppointmentItem,
    CapacityAnalysis,
    DailyAppointmentTrendPoint,
    HourlyDemandItem,
    ServiceBookingTrendItem,
    StaffWorkloadItem,
    WeekdayDemandItem,
)
from app.services.insights.periods import DEFAULT_SALON_TIMEZONE, ReportingPeriod


_WEEKDAY_NAMES = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
]

_TIMING_RE = re.compile(
    r"(\d{1,2}):(\d{2})\s*(AM|PM)\s*[-–to]+\s*(\d{1,2}):(\d{2})\s*(AM|PM)",
    re.IGNORECASE,
)


def _norm_status(raw: Optional[str]) -> str:
    return (raw or "").strip().lower()


def _parse_iso_dt_utc(raw: Any) -> Optional[datetime]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        if raw.tzinfo is not None:
            return raw.astimezone(timezone.utc).replace(tzinfo=None)
        return raw
    s = str(raw).strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:26], fmt)
        except Exception:
            continue
    return None


def _local_date_from_utc(dt_utc: Optional[datetime], tz_name: str) -> Optional[str]:
    if dt_utc is None:
        return None
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_SALON_TIMEZONE)
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%Y-%m-%d")


def _parse_hour(start_time: Optional[str], time_display: Optional[str]) -> Optional[int]:
    """Parse 24h hour (0-23) from start_time ('14:30') or fallback display time ('02:30 PM')."""
    if start_time:
        m = re.match(r"^\s*(\d{1,2}):(\d{2})", str(start_time))
        if m:
            h = int(m.group(1))
            if 0 <= h <= 23:
                return h
    if time_display:
        m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*(AM|PM)", str(time_display), re.IGNORECASE)
        if m:
            h = int(m.group(1)) % 12
            if m.group(3).upper() == "PM":
                h += 12
            return h
    return None


def _parse_minutes_of_day(raw_time: Optional[str]) -> Optional[int]:
    if not raw_time:
        return None
    m = re.match(r"^\s*(\d{1,2}):(\d{2})", str(raw_time))
    if not m:
        return None
    h, mn = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mn <= 59:
        return h * 60 + mn
    return None


def _parse_salon_timing(timing_str: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    """Parse SalonModel.timing like '10:00 AM - 09:00 PM (All Days)' -> (10, 21)."""
    if not timing_str:
        return None, None
    m = _TIMING_RE.search(timing_str)
    if not m:
        return None, None

    def _to_24(h_str: str, ampm: str) -> int:
        h = int(h_str) % 12
        if ampm.upper() == "PM":
            h += 12
        return h

    open_h = _to_24(m.group(1), m.group(3))
    close_h = _to_24(m.group(4), m.group(6))
    if close_h <= open_h:
        return None, None
    return open_h, close_h


def _pct(num: int, den: int) -> Optional[float]:
    if den <= 0:
        return None
    return round(num * 100.0 / den, 2)


def _pct_change(curr: int, prev: int) -> Optional[float]:
    if prev == 0:
        return None
    return round(((curr - prev) / prev) * 100.0, 2)


def _date_range_list(start_date: str, end_date: str) -> List[str]:
    d0 = datetime.strptime(start_date, "%Y-%m-%d").date()
    d1 = datetime.strptime(end_date, "%Y-%m-%d").date()
    days = (d1 - d0).days + 1
    return [(d0 + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(max(0, days))]


def _summarize_period_appts(
    appts: List[AppointmentModel],
    created_in_period_count: int,
    today_local: str,
    future_booked_count: int,
) -> AppointmentOverviewSummary:
    total_sched = len(appts)
    completed = confirmed = pending = in_prog = cancelled = rescheduled = no_show = unknown_past = 0

    for a in appts:
        st = _norm_status(a.status)
        if st in COMPLETED_STATUSES:
            completed += 1
        elif st in CANCELLED_STATUSES:
            cancelled += 1
        elif st in RESCHEDULED_STATUSES:
            rescheduled += 1
        elif st in NO_SHOW_STATUSES:
            no_show += 1
        elif st in IN_PROGRESS_STATUSES:
            in_prog += 1
            if (a.date or "") < today_local:
                unknown_past += 1
        elif st in PENDING_STATUSES:
            pending += 1
            if (a.date or "") < today_local:
                unknown_past += 1
        elif st in CONFIRMED_STATUSES:
            confirmed += 1
            if (a.date or "") < today_local:
                unknown_past += 1
        else:
            # Any unrecognized status in the past is tracked as unknown outcome, not no-show
            if (a.date or "") < today_local:
                unknown_past += 1

    # Exclude rescheduled rows from denominator to avoid double-counting
    effective_total = total_sched - rescheduled
    active_demand = effective_total - cancelled
    completion_den = active_demand

    return AppointmentOverviewSummary(
        total_created_in_period=created_in_period_count,
        total_scheduled_in_period=total_sched,
        active_scheduled_demand=max(0, active_demand),
        completed_count=completed,
        confirmed_count=confirmed,
        pending_count=pending,
        in_progress_count=in_prog,
        cancelled_count=cancelled,
        rescheduled_count=rescheduled,
        confirmed_no_show_count=no_show,
        unknown_outcome_count=unknown_past,
        future_booked_count=future_booked_count,
        completion_rate_percent=_pct(completed, completion_den),
        cancellation_rate_percent=_pct(cancelled, effective_total),
        no_show_rate_percent=_pct(no_show, effective_total),
    )


def compute_appointment_intelligence_data(
    db: Session,
    salon: SalonModel,
    effective_branch_id: Optional[str],
    is_branch_scoped: bool,
    period: ReportingPeriod,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Compute all deterministic S2-04 appointment intelligence metrics
    for the authorized salon/branch and reporting period.
    """
    now = now_utc or datetime.now(timezone.utc).replace(tzinfo=None)
    today_local = _local_date_from_utc(now, period.timezone_name) or now.strftime("%Y-%m-%d")
    warnings: List[str] = []

    # Load tenant appointments (bounded by salon_id)
    all_salon_appts: List[AppointmentModel] = (
        db.query(AppointmentModel)
        .filter(AppointmentModel.salon_id == salon.id)
        .all()
    )

    # Branch scoping
    if is_branch_scoped and effective_branch_id is not None:
        scoped_appts = [a for a in all_salon_appts if (a.branch_id or "") == effective_branch_id]
    else:
        scoped_appts = all_salon_appts

    # Partition by scheduled date vs created date
    curr_sched: List[AppointmentModel] = []
    prev_sched: List[AppointmentModel] = []
    created_curr_by_date: Counter = Counter()
    created_prev_count = 0
    future_booked_count = 0

    for a in scoped_appts:
        sched_d = (a.date or "").strip()
        st = _norm_status(a.status)

        if sched_d and period.start_date <= sched_d <= period.end_date:
            curr_sched.append(a)
        elif sched_d and period.previous_start_date <= sched_d <= period.previous_end_date:
            prev_sched.append(a)

        if sched_d and sched_d > today_local and st not in EXCLUDED_FROM_DEMAND_STATUSES | NO_SHOW_STATUSES:
            future_booked_count += 1

        cdt_utc = _parse_iso_dt_utc(a.created_at)
        clocal = _local_date_from_utc(cdt_utc, period.timezone_name)
        if clocal:
            if period.start_date <= clocal <= period.end_date:
                created_curr_by_date[clocal] += 1
            elif period.previous_start_date <= clocal <= period.previous_end_date:
                created_prev_count += 1

    created_curr_count = sum(created_curr_by_date.values())
    curr_overview = _summarize_period_appts(
        curr_sched, created_curr_count, today_local, future_booked_count
    )
    prev_overview = _summarize_period_appts(
        prev_sched, created_prev_count, today_local, 0
    )

    # Metric metadata with previous-period comparison
    metrics_meta = {
        "total_scheduled": AppointmentMetricMeta(
            metric_id="total_scheduled",
            label="Scheduled Appointments",
            value=float(curr_overview.active_scheduled_demand),
            previous_value=float(prev_overview.active_scheduled_demand),
            change_percent=_pct_change(
                curr_overview.active_scheduled_demand, prev_overview.active_scheduled_demand
            ),
            unit="count",
            definition="Scheduled appointments in period excluding cancelled and rescheduled rows.",
        ).model_dump(),
        "total_created": AppointmentMetricMeta(
            metric_id="total_created",
            label="Bookings Created",
            value=float(curr_overview.total_created_in_period),
            previous_value=float(prev_overview.total_created_in_period),
            change_percent=_pct_change(
                curr_overview.total_created_in_period, prev_overview.total_created_in_period
            ),
            unit="count",
            definition="Appointments created during the reporting period (by created_at in salon timezone).",
        ).model_dump(),
        "completed_count": AppointmentMetricMeta(
            metric_id="completed_count",
            label="Completed",
            value=float(curr_overview.completed_count),
            previous_value=float(prev_overview.completed_count),
            change_percent=_pct_change(
                curr_overview.completed_count, prev_overview.completed_count
            ),
            unit="count",
            definition="Appointments with status == 'completed'.",
        ).model_dump(),
        "cancellation_rate": AppointmentMetricMeta(
            metric_id="cancellation_rate",
            label="Cancellation Rate",
            value=curr_overview.cancellation_rate_percent or 0.0,
            previous_value=prev_overview.cancellation_rate_percent or 0.0,
            change_percent=None,
            unit="%",
            definition="Cancelled / (Scheduled excluding rescheduled) * 100.",
            available=curr_overview.cancellation_rate_percent is not None,
        ).model_dump(),
        "no_show_rate": AppointmentMetricMeta(
            metric_id="no_show_rate",
            label="Confirmed No-Show Rate",
            value=curr_overview.no_show_rate_percent or 0.0,
            previous_value=prev_overview.no_show_rate_percent or 0.0,
            change_percent=None,
            unit="%",
            definition="Confirmed no_show / (Scheduled excluding rescheduled) * 100. Past uncompleted appointments are not inferred as no-shows.",
            available=curr_overview.no_show_rate_percent is not None,
        ).model_dump(),
    }

    # Daily trends (all dates in period)
    all_dates = _date_range_list(period.start_date, period.end_date)
    by_date: Dict[str, List[AppointmentModel]] = defaultdict(list)
    for a in curr_sched:
        by_date[(a.date or "").strip()].append(a)

    daily_trends: List[DailyAppointmentTrendPoint] = []
    for d in all_dates:
        day_appts = by_date.get(d, [])
        sched_cnt = sum(1 for a in day_appts if _norm_status(a.status) not in RESCHEDULED_STATUSES)
        comp_cnt = sum(1 for a in day_appts if _norm_status(a.status) in COMPLETED_STATUSES)
        canc_cnt = sum(1 for a in day_appts if _norm_status(a.status) in CANCELLED_STATUSES)
        ns_cnt = sum(1 for a in day_appts if _norm_status(a.status) in NO_SHOW_STATUSES)
        resc_cnt = sum(1 for a in day_appts if _norm_status(a.status) in RESCHEDULED_STATUSES)
        daily_trends.append(
            DailyAppointmentTrendPoint(
                date=d,
                scheduled_total=sched_cnt,
                created_total=created_curr_by_date.get(d, 0),
                completed=comp_cnt,
                cancelled=canc_cnt,
                no_show=ns_cnt,
                rescheduled=resc_cnt,
            )
        )

    # Weekday demand
    wd_sched: Counter = Counter()
    wd_canc: Counter = Counter()
    wd_ns: Counter = Counter()
    for a in curr_sched:
        st = _norm_status(a.status)
        if st in RESCHEDULED_STATUSES:
            continue
        try:
            wd = datetime.strptime((a.date or "").strip(), "%Y-%m-%d").weekday()
        except Exception:
            continue
        if st in CANCELLED_STATUSES:
            wd_canc[wd] += 1
        elif st in NO_SHOW_STATUSES:
            wd_ns[wd] += 1
            wd_sched[wd] += 1
        else:
            wd_sched[wd] += 1

    total_wd_active = sum(wd_sched.values()) or 1
    weekday_demand = [
        WeekdayDemandItem(
            weekday_index=i,
            weekday_name=_WEEKDAY_NAMES[i],
            scheduled_count=wd_sched.get(i, 0),
            cancelled_count=wd_canc.get(i, 0),
            no_show_count=wd_ns.get(i, 0),
            share_percent=round(wd_sched.get(i, 0) * 100.0 / total_wd_active, 2),
        )
        for i in range(7)
    ]

    # Opening hours & Hourly demand
    open_h, close_h = _parse_salon_timing(salon.timing)
    hr_sched: Counter = Counter()
    hr_comp: Counter = Counter()
    hr_canc: Counter = Counter()
    for a in curr_sched:
        st = _norm_status(a.status)
        if st in RESCHEDULED_STATUSES:
            continue
        h = _parse_hour(a.start_time, a.time)
        if h is None:
            continue
        if st in CANCELLED_STATUSES:
            hr_canc[h] += 1
        else:
            hr_sched[h] += 1
            if st in COMPLETED_STATUSES:
                hr_comp[h] += 1

    hourly_demand: List[HourlyDemandItem] = []
    for h in range(24):
        within = True
        if open_h is not None and close_h is not None:
            within = open_h <= h < close_h
        if within or hr_sched.get(h, 0) > 0 or hr_canc.get(h, 0) > 0:
            hourly_demand.append(
                HourlyDemandItem(
                    hour=h,
                    hour_label=f"{h:02d}:00",
                    scheduled_count=hr_sched.get(h, 0),
                    completed_count=hr_comp.get(h, 0),
                    cancelled_count=hr_canc.get(h, 0),
                    is_within_opening_hours=within,
                )
            )

    peak_hours_sorted = sorted(
        [x for x in hourly_demand if x.scheduled_count > 0],
        key=lambda x: (-x.scheduled_count, x.hour),
    )
    peak_hour_labels = [x.hour_label for x in peak_hours_sorted[:3]]
    low_demand_labels = [
        x.hour_label
        for x in hourly_demand
        if x.is_within_opening_hours and x.scheduled_count == 0
    ]

    # Branch comparison
    branches = (
        db.query(BranchModel)
        .filter(BranchModel.salon_id == salon.id, BranchModel.is_active == True)  # noqa: E712
        .all()
    )
    branch_names = {b.id: b.name for b in branches}
    by_branch: Dict[str, List[AppointmentModel]] = defaultdict(list)
    for a in curr_sched:
        bid = a.branch_id or "Flagship"
        by_branch[bid].append(a)

    branch_comparisons: List[BranchAppointmentItem] = []
    for bid, b_appts in sorted(by_branch.items()):
        non_resc = [a for a in b_appts if _norm_status(a.status) not in RESCHEDULED_STATUSES]
        b_canc = sum(1 for a in non_resc if _norm_status(a.status) in CANCELLED_STATUSES)
        b_comp = sum(1 for a in non_resc if _norm_status(a.status) in COMPLETED_STATUSES)
        b_ns = sum(1 for a in non_resc if _norm_status(a.status) in NO_SHOW_STATUSES)
        b_active = len(non_resc) - b_canc
        b_hrs = Counter(
            h
            for a in non_resc
            if _norm_status(a.status) not in CANCELLED_STATUSES
            for h in [_parse_hour(a.start_time, a.time)]
            if h is not None
        )
        top_hr = f"{b_hrs.most_common(1)[0][0]:02d}:00" if b_hrs else None
        branch_comparisons.append(
            BranchAppointmentItem(
                branch_id=bid,
                branch_name=branch_names.get(bid, bid),
                scheduled_count=max(0, b_active),
                completed_count=b_comp,
                cancelled_count=b_canc,
                no_show_count=b_ns,
                cancellation_rate_percent=_pct(b_canc, len(non_resc)),
                peak_hour_label=top_hr,
            )
        )

    # Service booking trends
    svc_groups: Dict[str, List[AppointmentModel]] = defaultdict(list)
    for a in curr_sched:
        if _norm_status(a.status) in RESCHEDULED_STATUSES:
            continue
        sname = (a.service_name or "Unspecified Service").strip() or "Unspecified Service"
        svc_groups[sname].append(a)

    service_trends: List[ServiceBookingTrendItem] = []
    for sname, s_appts in svc_groups.items():
        s_canc = sum(1 for a in s_appts if _norm_status(a.status) in CANCELLED_STATUSES)
        s_comp = sum(1 for a in s_appts if _norm_status(a.status) in COMPLETED_STATUSES)
        s_ns = sum(1 for a in s_appts if _norm_status(a.status) in NO_SHOW_STATUSES)
        durs = [a.duration_minutes for a in s_appts if a.duration_minutes and a.duration_minutes > 0]
        service_trends.append(
            ServiceBookingTrendItem(
                service_name=sname,
                scheduled_count=len(s_appts) - s_canc,
                completed_count=s_comp,
                cancelled_count=s_canc,
                no_show_count=s_ns,
                avg_duration_minutes=round(sum(durs) / len(durs), 1) if durs else None,
            )
        )
    service_trends.sort(key=lambda x: (-x.scheduled_count, x.service_name))

    # Capacity & Staff workload analysis (strictly honest about missing shift/leave data)
    staff_q = (
        db.query(StaffModel)
        .filter(StaffModel.salon_id == salon.id, StaffModel.is_active == True)  # noqa: E712
        .all()
    )
    if is_branch_scoped and effective_branch_id is not None:
        scoped_staff = [s for s in staff_q if (s.branch_id or "") == effective_branch_id]
        matching_branch = next((b for b in branches if b.id == effective_branch_id), None)
        chairs = matching_branch.chairs if matching_branch else (salon.chairs or 0)
    else:
        scoped_staff = staff_q
        chairs = sum((b.chairs or 0) for b in branches) if branches else (salon.chairs or 0)

    active_curr = [
        a for a in curr_sched
        if _norm_status(a.status) not in EXCLUDED_FROM_DEMAND_STATUSES
    ]
    booked_minutes = sum(max(0, a.duration_minutes or 0) for a in active_curr)
    booked_hours = round(booked_minutes / 60.0, 2)

    period_days = len(all_dates)
    est_chair_hours: Optional[float] = None
    chair_util_pct: Optional[float] = None
    if open_h is not None and close_h is not None and chairs > 0 and period_days > 0:
        est_chair_hours = round(float(chairs * (close_h - open_h) * period_days), 2)
        if est_chair_hours > 0:
            chair_util_pct = round(booked_hours * 100.0 / est_chair_hours, 2)

    # Staff workload & overlap conflicts
    staff_appts: Dict[str, List[AppointmentModel]] = defaultdict(list)
    for a in active_curr:
        if a.staff_id:
            staff_appts[a.staff_id].append(a)

    staff_name_map = {s.id: s.name for s in scoped_staff}
    staff_workload: List[StaffWorkloadItem] = []
    total_overlaps = 0
    for sid, appts_list in staff_appts.items():
        # Detect overlaps per date
        by_day: Dict[str, List[Tuple[int, int]]] = defaultdict(list)
        mins_total = 0
        for a in appts_list:
            mins_total += max(0, a.duration_minutes or 0)
            s_min = _parse_minutes_of_day(a.start_time)
            e_min = _parse_minutes_of_day(a.end_time)
            if s_min is not None:
                if e_min is None or e_min <= s_min:
                    e_min = s_min + max(15, a.duration_minutes or 45)
                by_day[(a.date or "").strip()].append((s_min, e_min))
        overlaps = 0
        for _d, intervals in by_day.items():
            intervals.sort()
            for idx in range(1, len(intervals)):
                if intervals[idx][0] < intervals[idx - 1][1]:
                    overlaps += 1
        total_overlaps += overlaps
        sname = staff_name_map.get(sid) or (appts_list[0].staff_name or "Assigned Staff")
        staff_workload.append(
            StaffWorkloadItem(
                staff_id=sid,
                staff_name=sname,
                assigned_appointments=len(appts_list),
                assigned_minutes=mins_total,
                overlap_conflicts=overlaps,
            )
        )
    staff_workload.sort(key=lambda x: (-x.assigned_minutes, x.staff_id))

    cap_limitations = [
        "StaffModel does not store per-day shift schedules, leave, or holiday calendars; full staff-shift availability cannot be computed.",
        "Chair-hour reference assumes uniform daily opening hours from SalonModel.timing and does not account for ad-hoc holidays or maintenance blocks.",
    ]
    if open_h is None or close_h is None:
        cap_limitations.append("SalonModel.timing could not be parsed into open/close hours; chair-hour capacity is unavailable.")

    capacity = CapacityAnalysis(
        full_staff_shift_capacity_available=False,
        opening_hours_label=salon.timing,
        opening_hour_start=open_h,
        opening_hour_end=close_h,
        configured_chairs=chairs,
        active_staff_count=len(scoped_staff),
        estimated_chair_hours_available=est_chair_hours,
        booked_appointment_hours=booked_hours,
        chair_utilization_percent=chair_util_pct,
        underutilized_hours=low_demand_labels[:6],
        high_demand_hours=peak_hour_labels,
        staff_overlap_conflicts=total_overlaps,
        staff_workload=staff_workload[:20],
        limitations=cap_limitations,
    )

    if curr_overview.total_scheduled_in_period == 0:
        warnings.append("No scheduled appointments found in the selected reporting period.")
    if curr_overview.unknown_outcome_count > 0:
        warnings.append(
            f"{curr_overview.unknown_outcome_count} past appointment(s) remain in confirmed/pending/in_progress status (unknown outcome; not classified as no-shows)."
        )

    # Privacy-safe anonymised AI context (NO customer PII, NO raw notes, NO secrets)
    ai_context = {
        "period": {
            "start_date": period.start_date,
            "end_date": period.end_date,
            "timezone": period.timezone_name,
        },
        "overview": curr_overview.model_dump(),
        "previous_period_overview": {
            "active_scheduled_demand": prev_overview.active_scheduled_demand,
            "completed_count": prev_overview.completed_count,
            "cancelled_count": prev_overview.cancelled_count,
            "cancellation_rate_percent": prev_overview.cancellation_rate_percent,
            "no_show_rate_percent": prev_overview.no_show_rate_percent,
        },
        "peak_hours": peak_hour_labels,
        "underutilized_hours": low_demand_labels[:6],
        "busiest_weekdays": [
            {"weekday": w.weekday_name, "scheduled_count": w.scheduled_count}
            for w in sorted(weekday_demand, key=lambda x: -x.scheduled_count)[:3]
        ],
        "top_services": [
            {
                "service_name": s.service_name,
                "scheduled_count": s.scheduled_count,
                "cancelled_count": s.cancelled_count,
            }
            for s in service_trends[:8]
        ],
        "branch_comparisons": [b.model_dump() for b in branch_comparisons],
        "capacity_summary": {
            "full_staff_shift_capacity_available": False,
            "configured_chairs": chairs,
            "active_staff_count": len(scoped_staff),
            "booked_appointment_hours": booked_hours,
            "chair_utilization_percent": chair_util_pct,
            "staff_overlap_conflicts": total_overlaps,
        },
    }

    return {
        "salon_id": salon.id,
        "effective_branch_id": effective_branch_id,
        "is_branch_scoped": is_branch_scoped,
        "period": {
            "type": period.period_type.value,
            "start_date": period.start_date,
            "end_date": period.end_date,
            "previous_start_date": period.previous_start_date,
            "previous_end_date": period.previous_end_date,
            "timezone": period.timezone_name,
            "comparison_label": period.comparison_label,
        },
        "overview": curr_overview.model_dump(),
        "metrics": metrics_meta,
        "daily_trends": [d.model_dump() for d in daily_trends],
        "weekday_demand": [w.model_dump() for w in weekday_demand],
        "hourly_demand": [h.model_dump() for h in hourly_demand],
        "peak_hours": peak_hour_labels,
        "low_demand_hours": low_demand_labels,
        "branch_comparisons": [b.model_dump() for b in branch_comparisons],
        "service_trends": [s.model_dump() for s in service_trends[:20]],
        "capacity": capacity.model_dump(),
        "ai_context": ai_context,
        "data_quality": AppointmentDataQualityInfo(
            is_complete=len(warnings) == 0,
            warnings=warnings,
        ).model_dump(),
        "generated_at": now.isoformat() + "Z",
    }
