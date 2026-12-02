"""Idempotent synthetic UAT fixture seeder (UAT environment only)."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_app_env, verify_database_identity
from app.core.database import SessionLocal
from app.core.models import SalonModel, UserModel
from app.core.security import hash_password


def require_verified_uat() -> None:
    if get_app_env() != "uat":
        raise RuntimeError("REFUSED: uat_seed.py requires RUVEXI_ENV=uat.")
    identity = verify_database_identity(app_env="uat")
    if not identity.verified:
        raise RuntimeError(f"REFUSED: UAT database identity not verified ({identity.reason}).")


def seed_uat_fixtures(run_id: str = "baseline") -> dict:
    require_verified_uat()

    owner_pw = os.getenv("UAT_OWNER_PASSWORD", "").strip()
    manager_pw = os.getenv("UAT_MANAGER_PASSWORD", "").strip()
    rec_pw = os.getenv("UAT_RECEPTIONIST_PASSWORD", "").strip()
    if not (owner_pw and manager_pw and rec_pw):
        raise RuntimeError("UAT_OWNER_PASSWORD, UAT_MANAGER_PASSWORD, and UAT_RECEPTIONIST_PASSWORD are required.")

    prefix = f"UAT_P4_{run_id}_"
    salons = [
        {"id": "uat_salon_alpha", "name": f"{prefix}Alpha Maison", "slug": "uat-salon-alpha", "city": "Mumbai"},
        {"id": "uat_salon_beta", "name": f"{prefix}Beta Atelier", "slug": "uat-salon-beta", "city": "Bengaluru"},
    ]
    users = [
        {"id": "uat_owner_alpha", "salon_id": "uat_salon_alpha", "name": "UAT Owner Alpha", "email": "uat-owner-alpha@example.test", "role": "owner", "pw": owner_pw},
        {"id": "uat_manager_alpha", "salon_id": "uat_salon_alpha", "name": "UAT Manager Alpha", "email": "uat-manager-alpha@example.test", "role": "SALON_MANAGER", "pw": manager_pw},
        {"id": "uat_receptionist_alpha", "salon_id": "uat_salon_alpha", "name": "UAT Receptionist Alpha", "email": "uat-receptionist-alpha@example.test", "role": "SALON_RECEPTIONIST", "pw": rec_pw},
        {"id": "uat_owner_beta", "salon_id": "uat_salon_beta", "name": "UAT Owner Beta", "email": "uat-owner-beta@example.test", "role": "owner", "pw": owner_pw},
        {"id": "uat_manager_beta", "salon_id": "uat_salon_beta", "name": "UAT Manager Beta", "email": "uat-manager-beta@example.test", "role": "SALON_MANAGER", "pw": manager_pw},
    ]

    db = SessionLocal()
    created = {"salons": [], "users": []}
    try:
        for s in salons:
            if not db.query(SalonModel).filter(SalonModel.id == s["id"]).first():
                db.add(SalonModel(id=s["id"], name=s["name"], slug=s["slug"], city=s["city"], currency="₹"))
                created["salons"].append(s["id"])
        db.flush()

        for u in users:
            if not db.query(UserModel).filter(UserModel.id == u["id"]).first():
                db.add(
                    UserModel(
                        id=u["id"],
                        salon_id=u["salon_id"],
                        name=u["name"],
                        email=u["email"],
                        role=u["role"],
                        password_hash=hash_password(u["pw"]),
                        is_active=True,
                    )
                )
                created["users"].append(u["id"])
        db.commit()
    finally:
        db.close()

    return created


if __name__ == "__main__":
    result = seed_uat_fixtures(os.getenv("UAT_RUN_ID", "baseline"))
    print("Seeded UAT fixtures:", result)
