"""Server-side geofence verification, live staff presence tracking, and billing gate."""

from datetime import datetime, timedelta
import math
import uuid
from typing import Any, Dict, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.models import (
    BranchModel,
    SalonModel,
    StaffAttendanceLogModel,
    StaffLocationLogModel,
    StaffModel,
    UserModel,
)

DEFAULT_GEOFENCE_RADIUS_METERS = 100
MIN_GEOFENCE_RADIUS_METERS = 25
MAX_GEOFENCE_RADIUS_METERS = 2000
STALE_PRESENCE_SECONDS = 600  # 10 minutes heartbeat window
IST_OFFSET = timedelta(hours=5, minutes=30)


def ist_now(now_utc: Optional[datetime] = None) -> datetime:
    return (now_utc or datetime.utcnow()) + IST_OFFSET


def format_ist_time(dt_utc: Optional[datetime]) -> str:
    if not dt_utc:
        return ""
    naive = dt_utc.replace(tzinfo=None) if getattr(dt_utc, "tzinfo", None) else dt_utc
    return (naive + IST_OFFSET).strftime("%I:%M %p")


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two WGS84 coordinates in meters."""
    earth_radius_m = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * earth_radius_m * math.asin(min(1.0, math.sqrt(a)))


def parse_lat_lng(
    raw_lat: Any, raw_lng: Any, *, required: bool = False
) -> Tuple[Optional[float], Optional[float]]:
    lat_empty = raw_lat is None or str(raw_lat).strip() == ""
    lng_empty = raw_lng is None or str(raw_lng).strip() == ""
    if lat_empty and lng_empty:
        if required:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GPS location (latitude and longitude) is required.",
            )
        return None, None
    if lat_empty or lng_empty:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Both latitude and longitude must be provided together.",
        )
    try:
        lat = float(raw_lat)
        lng = float(raw_lng)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Latitude and longitude must be valid decimal numbers.",
        )
    if not (math.isfinite(lat) and -90.0 <= lat <= 90.0):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Latitude must be between -90 and 90.",
        )
    if not (math.isfinite(lng) and -180.0 <= lng <= 180.0):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Longitude must be between -180 and 180.",
        )
    return lat, lng


def parse_radius_meters(raw_radius: Any, default: int = DEFAULT_GEOFENCE_RADIUS_METERS) -> int:
    if raw_radius is None or str(raw_radius).strip() == "":
        return default
    try:
        val = int(round(float(raw_radius)))
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="geofenceRadiusMeters must be a valid number.",
        )
    if val < MIN_GEOFENCE_RADIUS_METERS or val > MAX_GEOFENCE_RADIUS_METERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Geofence radius must be between {MIN_GEOFENCE_RADIUS_METERS}m and {MAX_GEOFENCE_RADIUS_METERS}m.",
        )
    return val


def parse_accuracy(raw_acc: Any) -> Optional[float]:
    if raw_acc is None or str(raw_acc).strip() == "":
        return None
    try:
        val = float(raw_acc)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) and val >= 0 else None


def resolve_branch_for_staff(
    db: Session, salon_id: str, branch_id: Optional[str]
) -> Optional[BranchModel]:
    if branch_id and str(branch_id).strip():
        bid = str(branch_id).strip()
        br = (
            db.query(BranchModel)
            .filter(
                BranchModel.salon_id == salon_id,
                (BranchModel.id == bid) | (BranchModel.name.ilike(bid)),
            )
            .first()
        )
        if br:
            return br
    return (
        db.query(BranchModel)
        .filter(BranchModel.salon_id == salon_id)
        .order_by(BranchModel.created_at.asc())
        .first()
    )


def resolve_geofence_config(
    salon: SalonModel, branch: Optional[BranchModel] = None
) -> Dict[str, Any]:
    salon_enabled = True if salon.geofence_enabled is None else bool(salon.geofence_enabled)
    branch_enabled = branch.geofence_enabled if (branch is not None and branch.geofence_enabled is not None) else None
    enabled = salon_enabled if branch_enabled is None else bool(branch_enabled)

    if branch is not None and branch.latitude is not None and branch.longitude is not None:
        lat = float(branch.latitude)
        lng = float(branch.longitude)
        source = "branch"
        label = branch.name or salon.name
    elif salon.latitude is not None and salon.longitude is not None:
        lat = float(salon.latitude)
        lng = float(salon.longitude)
        source = "salon"
        label = (branch.name if branch else "") or salon.name
    else:
        lat = None
        lng = None
        source = "none"
        label = (branch.name if branch else "") or salon.name

    radius = DEFAULT_GEOFENCE_RADIUS_METERS
    if branch is not None and branch.geofence_radius_meters is not None:
        radius = int(branch.geofence_radius_meters)
    elif salon.geofence_radius_meters is not None:
        radius = int(salon.geofence_radius_meters)
    radius = max(MIN_GEOFENCE_RADIUS_METERS, min(MAX_GEOFENCE_RADIUS_METERS, radius))

    configured = lat is not None and lng is not None
    return {
        "enabled": enabled,
        "configured": configured,
        "active": bool(enabled and configured),
        "latitude": lat,
        "longitude": lng,
        "radiusMeters": radius,
        "source": source,
        "label": label,
    }


def evaluate_staff_presence(
    member: StaffModel,
    geofence_cfg: Dict[str, Any],
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now_utc or datetime.utcnow()
    active_gf = bool(geofence_cfg.get("active"))
    last_seen = member.last_seen_at
    if last_seen is not None and getattr(last_seen, "tzinfo", None):
        last_seen = last_seen.replace(tzinfo=None)
    left_at = member.left_geofence_at
    if left_at is not None and getattr(left_at, "tzinfo", None):
        left_at = left_at.replace(tzinfo=None)

    age_sec = (now - last_seen).total_seconds() if last_seen is not None else None
    is_stale = active_gf and (age_sec is None or age_sec > STALE_PRESENCE_SECONDS)

    if not member.is_clocked_in:
        presence_status = "offline"
        is_online = False
        out_of_bounds = False
        signal_lost = False
        reason = "Not checked in."
    elif active_gf and not bool(member.is_within_geofence):
        presence_status = "offline"
        is_online = False
        out_of_bounds = True
        signal_lost = False
        left_lbl = format_ist_time(left_at)
        dist_txt = f"{round(float(member.last_distance_meters))}m" if member.last_distance_meters is not None else "outside"
        reason = (
            f"Out of salon radius ({dist_txt} away; left at {left_lbl})."
            if left_lbl
            else f"Out of salon radius ({dist_txt} away)."
        )
    elif is_stale:
        presence_status = "offline"
        is_online = False
        out_of_bounds = False
        signal_lost = True
        reason = "Location signal expired. Re-verify inside the salon."
    else:
        presence_status = "online"
        is_online = True
        out_of_bounds = False
        signal_lost = False
        reason = ""

    return {
        "isOnline": is_online,
        "presenceStatus": presence_status,
        "outOfBounds": out_of_bounds,
        "signalLost": signal_lost,
        "isWithinGeofence": bool(member.is_within_geofence),
        "lastDistanceMeters": round(float(member.last_distance_meters), 1)
        if member.last_distance_meters is not None
        else None,
        "lastSeenAt": last_seen.isoformat() if last_seen else None,
        "lastSeenLabel": format_ist_time(last_seen),
        "leftGeofenceAt": left_at.isoformat() if left_at else None,
        "leftGeofenceLabel": format_ist_time(left_at),
        "clockedOutAt": member.clocked_out_at or "",
        "geofenceActive": active_gf,
        "geofenceRadiusMeters": int(geofence_cfg.get("radiusMeters") or DEFAULT_GEOFENCE_RADIUS_METERS),
        "canBillNow": is_online if active_gf else bool(member.is_clocked_in or not geofence_cfg.get("configured")),
        "presenceReason": reason,
    }


def record_staff_location_event(
    db: Session,
    salon_id: str,
    member: StaffModel,
    event_type: str,
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    distance_m: Optional[float] = None,
    radius_m: Optional[int] = None,
    accuracy_m: Optional[float] = None,
    created_at: Optional[datetime] = None,
) -> StaffLocationLogModel:
    ev = StaffLocationLogModel(
        id=f"sloc_{uuid.uuid4().hex[:14]}",
        salon_id=salon_id,
        branch_id=member.branch_id or "",
        staff_id=member.id,
        staff_name=member.name,
        event_type=event_type,
        latitude=lat,
        longitude=lng,
        distance_meters=round(float(distance_m), 1) if distance_m is not None else None,
        radius_meters=int(radius_m) if radius_m is not None else None,
        accuracy_meters=round(float(accuracy_m), 1) if accuracy_m is not None else None,
        created_at=created_at or datetime.utcnow(),
    )
    db.add(ev)
    return ev


def _compute_hours_worked(clock_in_label: str, now_ist: datetime) -> float:
    if not clock_in_label:
        return 0.0
    try:
        parsed_time = datetime.strptime(clock_in_label.strip(), "%I:%M %p")
        in_dt = now_ist.replace(
            hour=parsed_time.hour, minute=parsed_time.minute, second=0, microsecond=0
        )
        diff_hrs = (now_ist - in_dt).total_seconds() / 3600.0
        if diff_hrs < 0:
            diff_hrs += 24.0
        return round(max(0.0, min(diff_hrs, 24.0)), 2)
    except Exception:
        return 0.0


def upsert_daily_attendance(
    db: Session,
    salon_id: str,
    member: StaffModel,
    actor_user_id: Optional[str],
    is_check_in: bool,
    now_utc: Optional[datetime] = None,
) -> StaffAttendanceLogModel:
    now = now_utc or datetime.utcnow()
    cur_ist = ist_now(now)
    time_label = cur_ist.strftime("%I:%M %p")
    today_iso = cur_ist.strftime("%Y-%m-%d")

    att_log = (
        db.query(StaffAttendanceLogModel)
        .filter(
            StaffAttendanceLogModel.salon_id == salon_id,
            StaffAttendanceLogModel.staff_id == member.id,
            StaffAttendanceLogModel.work_date == today_iso,
        )
        .first()
    )
    if not att_log:
        att_log = StaffAttendanceLogModel(
            id=f"att_{uuid.uuid4().hex[:14]}",
            salon_id=salon_id,
            branch_id=member.branch_id or "",
            staff_id=member.id,
            staff_name=member.name,
            work_date=today_iso,
            status="present",
            clock_in_at=time_label if is_check_in else "",
            clock_out_at="" if is_check_in else time_label,
            hours_worked=0.0 if is_check_in else 0.0,
            marked_by_user_id=actor_user_id,
            created_at=now,
        )
        db.add(att_log)
    else:
        if (att_log.status or "").lower() not in ("absent", "leave", "half_day", "holiday"):
            att_log.status = "present"
        if is_check_in:
            att_log.clock_in_at = att_log.clock_in_at or time_label
            att_log.clock_out_at = ""
        else:
            att_log.clock_out_at = time_label
            computed = _compute_hours_worked(att_log.clock_in_at or member.clocked_in_at or "", cur_ist)
            if computed > 0:
                att_log.hours_worked = computed
    return att_log


def apply_location_ping(
    db: Session,
    salon: SalonModel,
    branch: Optional[BranchModel],
    member: StaffModel,
    lat: float,
    lng: float,
    accuracy_m: Optional[float] = None,
    now_utc: Optional[datetime] = None,
) -> Tuple[bool, float, Dict[str, Any]]:
    """Updates staff member location and transitions between online / out-of-bounds (offline)."""
    now = now_utc or datetime.utcnow()
    cfg = resolve_geofence_config(salon, branch)
    radius_m = int(cfg["radiusMeters"])
    member.last_latitude = lat
    member.last_longitude = lng
    member.last_seen_at = now

    if not cfg["active"]:
        member.is_within_geofence = True
        member.last_distance_meters = 0.0
        if member.is_clocked_in:
            member.status = "clocked_in"
        return True, 0.0, cfg

    dist_m = haversine_meters(lat, lng, float(cfg["latitude"]), float(cfg["longitude"]))
    member.last_distance_meters = round(dist_m, 1)
    was_inside = bool(member.is_within_geofence)
    is_inside = dist_m <= float(radius_m)

    if is_inside:
        member.is_within_geofence = True
        if member.is_clocked_in:
            if not was_inside or member.left_geofence_at is not None:
                record_staff_location_event(
                    db, salon.id, member, "re_entered", lat, lng, dist_m, radius_m, accuracy_m, now
                )
            member.left_geofence_at = None
            member.status = "clocked_in"
    else:
        member.is_within_geofence = False
        if member.is_clocked_in:
            if was_inside or member.left_geofence_at is None:
                member.left_geofence_at = now
                record_staff_location_event(
                    db, salon.id, member, "out_of_bounds", lat, lng, dist_m, radius_m, accuracy_m, now
                )
            member.status = "out_of_bounds"

    return is_inside, round(dist_m, 1), cfg


def perform_staff_check_in(
    db: Session,
    salon: SalonModel,
    branch: Optional[BranchModel],
    member: StaffModel,
    actor_user_id: Optional[str],
    lat: Optional[float],
    lng: Optional[float],
    accuracy_m: Optional[float] = None,
    bypass_geofence: bool = False,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now_utc or datetime.utcnow()
    cfg = resolve_geofence_config(salon, branch)
    dist_m: Optional[float] = None

    if cfg["active"] and not bypass_geofence:
        if lat is None or lng is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please enable GPS location to check in within the salon radius.",
            )
        dist_m = haversine_meters(lat, lng, float(cfg["latitude"]), float(cfg["longitude"]))
        radius_m = int(cfg["radiusMeters"])
        if dist_m > float(radius_m):
            record_staff_location_event(
                db, salon.id, member, "out_of_bounds", lat, lng, dist_m, radius_m, accuracy_m, now
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Cannot check in: you are {round(dist_m)}m away from {cfg['label']}. "
                    f"Move within {radius_m}m of the salon to check in."
                ),
            )

    cur_ist = ist_now(now)
    member.is_clocked_in = True
    member.status = "clocked_in"
    member.clocked_in_at = cur_ist.strftime("%I:%M %p")
    member.clocked_out_at = ""
    member.is_within_geofence = True
    member.left_geofence_at = None
    member.last_seen_at = now
    if lat is not None and lng is not None:
        member.last_latitude = lat
        member.last_longitude = lng
        if dist_m is None and cfg["configured"]:
            dist_m = haversine_meters(lat, lng, float(cfg["latitude"]), float(cfg["longitude"]))
        member.last_distance_meters = round(dist_m, 1) if dist_m is not None else None

    upsert_daily_attendance(db, salon.id, member, actor_user_id, is_check_in=True, now_utc=now)
    record_staff_location_event(
        db, salon.id, member, "check_in", lat, lng, dist_m, cfg["radiusMeters"], accuracy_m, now
    )
    return cfg


def perform_staff_check_out(
    db: Session,
    salon: SalonModel,
    branch: Optional[BranchModel],
    member: StaffModel,
    actor_user_id: Optional[str],
    lat: Optional[float] = None,
    lng: Optional[float] = None,
    accuracy_m: Optional[float] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    now = now_utc or datetime.utcnow()
    cfg = resolve_geofence_config(salon, branch)
    dist_m: Optional[float] = None
    if lat is not None and lng is not None:
        member.last_latitude = lat
        member.last_longitude = lng
        member.last_seen_at = now
        if cfg["configured"]:
            dist_m = haversine_meters(lat, lng, float(cfg["latitude"]), float(cfg["longitude"]))
            member.last_distance_meters = round(dist_m, 1)

    cur_ist = ist_now(now)
    member.is_clocked_in = False
    member.is_within_geofence = False
    member.status = "clocked_out"
    member.clocked_out_at = cur_ist.strftime("%I:%M %p")

    upsert_daily_attendance(db, salon.id, member, actor_user_id, is_check_in=False, now_utc=now)
    record_staff_location_event(
        db, salon.id, member, "check_out", lat, lng, dist_m, cfg["radiusMeters"], accuracy_m, now
    )
    return cfg


def assert_staff_can_bill_with_geofence(
    db: Session,
    salon: SalonModel,
    branch: Optional[BranchModel],
    staff_caller: StaffModel,
    payload: Dict[str, Any],
    now_utc: Optional[datetime] = None,
) -> None:
    """Enforces check-in and inside-radius gate strictly for SALON_STAFF billing."""
    cfg = resolve_geofence_config(salon, branch)
    if not cfg["active"]:
        return

    now = now_utc or datetime.utcnow()
    if not staff_caller.is_clocked_in:
        record_staff_location_event(
            db, salon.id, staff_caller, "billing_blocked", None, None, None, cfg["radiusMeters"], None, now
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please check in at the salon before creating a bill.",
        )

    raw_lat = payload.get("latitude") if "latitude" in payload else payload.get("staffLatitude")
    raw_lng = payload.get("longitude") if "longitude" in payload else payload.get("staffLongitude")
    lat, lng = parse_lat_lng(raw_lat, raw_lng, required=False)
    acc = parse_accuracy(payload.get("accuracyMeters") if "accuracyMeters" in payload else payload.get("accuracy"))

    if lat is not None and lng is not None:
        is_inside, dist_m, _ = apply_location_ping(db, salon, branch, staff_caller, lat, lng, acc, now)
        if not is_inside:
            left_lbl = format_ist_time(staff_caller.left_geofence_at)
            record_staff_location_event(
                db, salon.id, staff_caller, "billing_blocked", lat, lng, dist_m, cfg["radiusMeters"], acc, now
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Billing locked: you are {round(dist_m)}m away from {cfg['label']} "
                    f"(outside {cfg['radiusMeters']}m radius{f', left at {left_lbl}' if left_lbl else ''}). "
                    f"Return inside the salon to bill."
                ),
            )
        db.flush()
        return

    presence = evaluate_staff_presence(staff_caller, cfg, now)
    if not presence["isOnline"]:
        record_staff_location_event(
            db,
            salon.id,
            staff_caller,
            "billing_blocked",
            staff_caller.last_latitude,
            staff_caller.last_longitude,
            staff_caller.last_distance_meters,
            cfg["radiusMeters"],
            None,
            now,
        )
        db.commit()
        msg = presence["presenceReason"] or "Return inside the salon radius to bill."
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Billing locked: {msg}",
        )
