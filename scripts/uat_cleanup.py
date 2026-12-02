"""Ownership-scoped UAT test-run cleanup tool (UAT environment only)."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_app_env, verify_database_identity
from app.core.database import SessionLocal
from app.core.models import AppointmentModel, CustomerModel, InvoiceModel, ServiceModel


def cleanup_uat_run(run_id: str, salon_id: str, dry_run: bool = True) -> dict:
    if get_app_env() != "uat":
        raise RuntimeError("REFUSED: uat_cleanup.py requires RUVEXI_ENV=uat.")
    identity = verify_database_identity(app_env="uat")
    if not identity.verified:
        raise RuntimeError(f"REFUSED: UAT database identity not verified ({identity.reason}).")
    if not run_id or not salon_id:
        raise ValueError("Both --run-id and --salon-id are required for ownership-scoped cleanup.")

    prefix = f"UAT_P4_{run_id}_%"
    db = SessionLocal()
    summary = {"run_id": run_id, "salon_id": salon_id, "dry_run": dry_run, "deleted_ids": {}}
    try:
        targets = [
            ("invoices", InvoiceModel, InvoiceModel.customer_name),
            ("appointments", AppointmentModel, AppointmentModel.customer_name),
            ("customers", CustomerModel, CustomerModel.name),
            ("services", ServiceModel, ServiceModel.name),
        ]
        for label, model, name_col in targets:
            rows = (
                db.query(model)
                .filter(model.salon_id == salon_id, name_col.like(prefix))
                .all()
            )
            ids = [r.id for r in rows]
            summary["deleted_ids"][label] = ids
            if not dry_run:
                for row in rows:
                    db.delete(row)
        if not dry_run:
            db.commit()
    finally:
        db.close()

    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean up UAT_P4_<run_id>_* records for a specific salon.")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--salon-id", required=True)
    parser.add_argument("--execute", action="store_true", help="Actually delete records (default is dry-run)")
    args = parser.parse_args()
    print(cleanup_uat_run(args.run_id, args.salon_id, dry_run=not args.execute))
