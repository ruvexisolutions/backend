"""Create AI Personal Hairstyle Consultant tables and Supabase PostgreSQL RLS policies.

Revision ID: 0013_hair_consultant_tables
Revises: 0012_combined_packages_entitlements
Create Date: 2026-12-21 12:00:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0013_hair_consultant_tables"
down_revision: Union[str, Sequence[str], None] = "0012_combined_packages_entitlements"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

USER_OWNED_TABLES = [
    "user_profiles",
    "facial_analyses",
    "hair_analyses",
    "user_preferences",
    "hairstyle_recommendations",
    "hairstyle_customisations",
    "generated_previews",
    "saved_hairstyles",
    "barber_reports",
    "analysis_history",
]


def upgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    dialect_name = "postgresql" if is_offline else bind.dialect.name
    inspector = None if is_offline else sa.inspect(bind)
    existing = set() if is_offline else set(inspector.get_table_names())

    if "user_profiles" not in existing:
        op.create_table(
            "user_profiles",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("photo_processing_consent", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("consent_version", sa.String(32), nullable=False, server_default="v1.0"),
            sa.Column("consented_at", sa.DateTime(), nullable=True),
            sa.Column("model_training_consent", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("retention_days", sa.Integer(), nullable=False, server_default="30"),
            sa.Column("active_analysis_id", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_user_profiles_user_id", "user_profiles", ["user_id"], unique=True)
        op.create_index("ix_user_profiles_salon_id", "user_profiles", ["salon_id"])
        op.create_index("ix_user_profiles_user_salon", "user_profiles", ["user_id", "salon_id"])

    if "facial_analyses" not in existing:
        op.create_table(
            "facial_analyses",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="completed"),
            sa.Column("front_photo_path", sa.Text(), nullable=True),
            sa.Column("left_photo_path", sa.Text(), nullable=True),
            sa.Column("right_photo_path", sa.Text(), nullable=True),
            sa.Column("photos_deleted_at", sa.DateTime(), nullable=True),
            sa.Column("photo_validation_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("mediapipe_metrics_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("primary_face_shape", sa.String(64), nullable=False, server_default="uncertain"),
            sa.Column("secondary_characteristics_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("is_hybrid", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("proportions_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("hairline_shape", sa.String(64), nullable=False, server_default=""),
            sa.Column("symmetry_notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("confidence_score", sa.Float(), nullable=False, server_default="0"),
            sa.Column("confidence_level", sa.String(32), nullable=False, server_default="low"),
            sa.Column("explanation", sa.Text(), nullable=False, server_default=""),
            sa.Column("uncertainty_notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("ai_provider", sa.String(64), nullable=False, server_default=""),
            sa.Column("ai_model", sa.String(128), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_facial_analyses_user_id", "facial_analyses", ["user_id"])
        op.create_index("ix_facial_analyses_salon_id", "facial_analyses", ["salon_id"])
        op.create_index("ix_facial_analyses_user_created", "facial_analyses", ["user_id", "created_at"])
        op.create_index("ix_facial_analyses_salon_user", "facial_analyses", ["salon_id", "user_id"])

    if "hair_analyses" not in existing:
        op.create_table(
            "hair_analyses",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("hair_type", sa.String(32), nullable=False, server_default="uncertain"),
            sa.Column("density", sa.String(32), nullable=False, server_default="uncertain"),
            sa.Column("thickness", sa.String(32), nullable=False, server_default="uncertain"),
            sa.Column("volume", sa.String(32), nullable=False, server_default="uncertain"),
            sa.Column("natural_direction", sa.String(128), nullable=False, server_default=""),
            sa.Column("existing_length", sa.String(64), nullable=False, server_default=""),
            sa.Column("hairline_characteristics", sa.Text(), nullable=False, server_default=""),
            sa.Column("visible_recession_notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("confidence_score", sa.Float(), nullable=False, server_default="0"),
            sa.Column("confidence_level", sa.String(32), nullable=False, server_default="low"),
            sa.Column("non_medical_disclaimer", sa.Text(), nullable=False, server_default=""),
            sa.Column("ai_provider", sa.String(64), nullable=False, server_default=""),
            sa.Column("ai_model", sa.String(128), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_hair_analyses_user_id", "hair_analyses", ["user_id"])
        op.create_index("ix_hair_analyses_salon_id", "hair_analyses", ["salon_id"])
        op.create_index("ix_hair_analyses_facial_analysis_id", "hair_analyses", ["facial_analysis_id"])
        op.create_index("ix_hair_analyses_user_created", "hair_analyses", ["user_id", "created_at"])

    if "user_preferences" not in existing:
        op.create_table(
            "user_preferences",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("preferred_length", sa.String(32), nullable=True),
            sa.Column("appearance", sa.String(32), nullable=True),
            sa.Column("maintenance", sa.String(32), nullable=True),
            sa.Column("styling_products", sa.String(32), nullable=True),
            sa.Column("fade_preference", sa.String(32), nullable=True),
            sa.Column("willingness_to_experiment", sa.String(32), nullable=True),
            sa.Column("notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_user_preferences_user_id", "user_preferences", ["user_id"])
        op.create_index("ix_user_preferences_salon_id", "user_preferences", ["salon_id"])
        op.create_index("ix_user_preferences_facial_analysis_id", "user_preferences", ["facial_analysis_id"])
        op.create_index("ix_user_preferences_user_analysis", "user_preferences", ["user_id", "facial_analysis_id"])

    if "hairstyle_catalogue" not in existing:
        op.create_table(
            "hairstyle_catalogue",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("category", sa.String(64), nullable=False),
            sa.Column("length_class", sa.String(32), nullable=False),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("suitable_face_shapes_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("compatible_hair_types_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("compatible_densities_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("appearances_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("maintenance_level", sa.String(32), nullable=False, server_default="medium"),
            sa.Column("styling_product_level", sa.String(32), nullable=False, server_default="occasional"),
            sa.Column("styling_time_minutes", sa.Integer(), nullable=False, server_default="10"),
            sa.Column("top_length_range", sa.String(64), nullable=False, server_default=""),
            sa.Column("side_length_range", sa.String(64), nullable=False, server_default=""),
            sa.Column("fade_options_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("default_fade", sa.String(64), nullable=False, server_default=""),
            sa.Column("recommended_products_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("styling_instructions_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("barber_cutting_notes_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("fringe_notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("beard_compatibility", sa.String(128), nullable=False, server_default=""),
            sa.Column("recession_friendly", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("experimental_level", sa.String(32), nullable=False, server_default="conservative"),
            sa.Column("less_suitable_notes_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("tryon_haircut_id", sa.String(64), nullable=False, server_default=""),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_hairstyle_catalogue_category", "hairstyle_catalogue", ["category"])
        op.create_index("ix_hairstyle_catalogue_length_class", "hairstyle_catalogue", ["length_class"])

    if "hairstyle_recommendations" not in existing:
        op.create_table(
            "hairstyle_recommendations",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("hair_analysis_id", sa.String(64), sa.ForeignKey("hair_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("preference_id", sa.String(64), sa.ForeignKey("user_preferences.id", ondelete="SET NULL"), nullable=True),
            sa.Column("top_recommendations_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("experimental_alternatives_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("less_suitable_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("engine_version", sa.String(32), nullable=False, server_default="v1.0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_hairstyle_recommendations_user_id", "hairstyle_recommendations", ["user_id"])
        op.create_index("ix_hairstyle_recommendations_salon_id", "hairstyle_recommendations", ["salon_id"])
        op.create_index("ix_hairstyle_recommendations_facial_analysis_id", "hairstyle_recommendations", ["facial_analysis_id"])
        op.create_index("ix_hairstyle_recs_user_analysis", "hairstyle_recommendations", ["user_id", "facial_analysis_id"])

    if "hairstyle_customisations" not in existing:
        op.create_table(
            "hairstyle_customisations",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("hairstyle_id", sa.String(64), nullable=False),
            sa.Column("fade_type", sa.String(32), nullable=False, server_default="default"),
            sa.Column("hair_length", sa.String(32), nullable=False, server_default="recommended"),
            sa.Column("front_volume", sa.String(32), nullable=False, server_default="medium"),
            sa.Column("hair_texture", sa.String(32), nullable=False, server_default="natural"),
            sa.Column("fringe", sa.String(32), nullable=False, server_default="none"),
            sa.Column("side_part", sa.String(32), nullable=False, server_default="none"),
            sa.Column("hair_direction", sa.String(64), nullable=False, server_default="natural"),
            sa.Column("beard_compatibility", sa.String(64), nullable=False, server_default="keep_current"),
            sa.Column("hair_color", sa.String(64), nullable=False, server_default="keep_natural"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_hairstyle_customisations_user_id", "hairstyle_customisations", ["user_id"])
        op.create_index("ix_hairstyle_customisations_salon_id", "hairstyle_customisations", ["salon_id"])
        op.create_index("ix_hairstyle_customisations_facial_analysis_id", "hairstyle_customisations", ["facial_analysis_id"])
        op.create_index("ix_hairstyle_custom_user_style", "hairstyle_customisations", ["user_id", "hairstyle_id"])

    if "generated_previews" not in existing:
        op.create_table(
            "generated_previews",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("hairstyle_id", sa.String(64), nullable=False),
            sa.Column("hairstyle_name", sa.String(128), nullable=False),
            sa.Column("customisation_id", sa.String(64), sa.ForeignKey("hairstyle_customisations.id", ondelete="SET NULL"), nullable=True),
            sa.Column("view_angle", sa.String(16), nullable=False, server_default="front"),
            sa.Column("source_storage_path", sa.Text(), nullable=True),
            sa.Column("preview_storage_path", sa.Text(), nullable=True),
            sa.Column("provider", sa.String(64), nullable=False, server_default="gemini"),
            sa.Column("model", sa.String(128), nullable=False, server_default=""),
            sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("identity_disclaimer", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_generated_previews_user_id", "generated_previews", ["user_id"])
        op.create_index("ix_generated_previews_salon_id", "generated_previews", ["salon_id"])
        op.create_index("ix_generated_previews_facial_analysis_id", "generated_previews", ["facial_analysis_id"])
        op.create_index("ix_generated_previews_user_created", "generated_previews", ["user_id", "created_at"])
        op.create_index("ix_generated_previews_analysis", "generated_previews", ["facial_analysis_id", "status"])

    if "saved_hairstyles" not in existing:
        op.create_table(
            "saved_hairstyles",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("hairstyle_id", sa.String(64), nullable=False),
            sa.Column("hairstyle_name", sa.String(128), nullable=False),
            sa.Column("preview_id", sa.String(64), sa.ForeignKey("generated_previews.id", ondelete="SET NULL"), nullable=True),
            sa.Column("customisation_id", sa.String(64), sa.ForeignKey("hairstyle_customisations.id", ondelete="SET NULL"), nullable=True),
            sa.Column("suitability_score", sa.Integer(), nullable=True),
            sa.Column("is_final_selection", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_saved_hairstyles_user_id", "saved_hairstyles", ["user_id"])
        op.create_index("ix_saved_hairstyles_salon_id", "saved_hairstyles", ["salon_id"])
        op.create_index("ix_saved_hairstyles_facial_analysis_id", "saved_hairstyles", ["facial_analysis_id"])
        op.create_index("ix_saved_hairstyles_user_analysis", "saved_hairstyles", ["user_id", "facial_analysis_id"])

    if "barber_reports" not in existing:
        op.create_table(
            "barber_reports",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False),
            sa.Column("hairstyle_id", sa.String(64), nullable=False),
            sa.Column("hairstyle_name", sa.String(128), nullable=False),
            sa.Column("preview_id", sa.String(64), sa.ForeignKey("generated_previews.id", ondelete="SET NULL"), nullable=True),
            sa.Column("customisation_id", sa.String(64), sa.ForeignKey("hairstyle_customisations.id", ondelete="SET NULL"), nullable=True),
            sa.Column("share_token", sa.String(64), nullable=False, unique=True),
            sa.Column("report_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("pdf_storage_path", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_barber_reports_user_id", "barber_reports", ["user_id"])
        op.create_index("ix_barber_reports_salon_id", "barber_reports", ["salon_id"])
        op.create_index("ix_barber_reports_facial_analysis_id", "barber_reports", ["facial_analysis_id"])
        op.create_index("ix_barber_reports_share_token", "barber_reports", ["share_token"], unique=True)
        op.create_index("ix_barber_reports_user_created", "barber_reports", ["user_id", "created_at"])

    if "analysis_history" not in existing:
        op.create_table(
            "analysis_history",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("salon_id", sa.String(64), sa.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False),
            sa.Column("facial_analysis_id", sa.String(64), sa.ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=True),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("summary", sa.String(255), nullable=False, server_default=""),
            sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_analysis_history_user_id", "analysis_history", ["user_id"])
        op.create_index("ix_analysis_history_salon_id", "analysis_history", ["salon_id"])
        op.create_index("ix_analysis_history_facial_analysis_id", "analysis_history", ["facial_analysis_id"])
        op.create_index("ix_analysis_history_user_created", "analysis_history", ["user_id", "created_at"])

    # Enable Supabase PostgreSQL Row Level Security (backend service role bypasses RLS automatically).
    if dialect_name == "postgresql":
        for tbl in USER_OWNED_TABLES:
            op.execute(sa.text(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY"))
            op.execute(sa.text(f"DROP POLICY IF EXISTS {tbl}_owner_select ON {tbl}"))
            op.execute(sa.text(f"DROP POLICY IF EXISTS {tbl}_owner_write ON {tbl}"))
            op.execute(
                sa.text(
                    f"CREATE POLICY {tbl}_owner_select ON {tbl} "
                    f"FOR SELECT USING (auth.uid()::text = user_id)"
                )
            )
            op.execute(
                sa.text(
                    f"CREATE POLICY {tbl}_owner_write ON {tbl} "
                    f"FOR ALL USING (auth.uid()::text = user_id) WITH CHECK (auth.uid()::text = user_id)"
                )
            )
        op.execute(sa.text("ALTER TABLE hairstyle_catalogue ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.text("DROP POLICY IF EXISTS hairstyle_catalogue_read ON hairstyle_catalogue"))
        op.execute(
            sa.text(
                "CREATE POLICY hairstyle_catalogue_read ON hairstyle_catalogue "
                "FOR SELECT USING (is_active = TRUE)"
            )
        )


def downgrade() -> None:
    is_offline = op.get_context().as_sql
    bind = op.get_bind()
    inspector = None if is_offline else sa.inspect(bind)
    existing = set() if is_offline else set(inspector.get_table_names())

    for tbl in (
        "analysis_history",
        "barber_reports",
        "saved_hairstyles",
        "generated_previews",
        "hairstyle_customisations",
        "hairstyle_recommendations",
        "hairstyle_catalogue",
        "user_preferences",
        "hair_analyses",
        "facial_analyses",
        "user_profiles",
    ):
        if is_offline or tbl in existing:
            op.drop_table(tbl)
