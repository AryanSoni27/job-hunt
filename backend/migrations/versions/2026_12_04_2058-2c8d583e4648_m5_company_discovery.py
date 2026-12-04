"""m5 company discovery

Adds review status to companies and career sources, detection metadata on
career sources, a provenance table (company_discovery_records), and new enum
values (discovery sources csv_import/public_directory; run types for company
import/discovery/career detection). Enum value changes and CHECKs on existing
tables are hand-written (autogenerate does not detect them).

Companies that existed before M5 were added manually, so they are marked verified.

Revision ID: 2c8d583e4648
Revises: 5accdd93b5cb
Create Date: 2026-12-04 20:58:30.988676

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '2c8d583e4648'
down_revision: Union[str, Sequence[str], None] = '5accdd93b5cb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_DISCOVERY_SOURCES = ("manual", "seed_list", "search_engine", "ats_directory", "job_board", "other")
NEW_DISCOVERY_SOURCES = ("manual", "seed_list", "csv_import", "public_directory", "search_engine",
                         "ats_directory", "job_board", "other")
OLD_RUN_TYPES = ("manual", "scheduled", "single_company", "single_source")
NEW_RUN_TYPES = OLD_RUN_TYPES + ("company_import", "company_discovery", "career_detection")
REVIEW_STATUSES = ("pending_review", "verified", "rejected")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _swap_check(table: str, name: str, column: str, values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, _in(column, values))


def upgrade() -> None:
    """Upgrade schema."""
    _swap_check("companies", "discovery_source", "discovery_source", NEW_DISCOVERY_SOURCES)
    _swap_check("job_discovery_runs", "discovery_run_type", "run_type", NEW_RUN_TYPES)

    op.create_table('company_discovery_records',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('company_id', sa.Uuid(), nullable=False),
    sa.Column('discovery_run_id', sa.Uuid(), nullable=True),
    sa.Column('discovery_source', sa.Enum(*NEW_DISCOVERY_SOURCES, name='discovery_source', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('source_name', sa.String(length=100), nullable=False),
    sa.Column('source_reference', sa.String(length=1000), nullable=False),
    sa.Column('raw_data', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("jsonb_typeof(raw_data) = 'object'", name=op.f('ck_company_discovery_records_raw_data_is_object')),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], name=op.f('fk_company_discovery_records_company_id_companies'), ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['discovery_run_id'], ['job_discovery_runs.id'], name=op.f('fk_company_discovery_records_discovery_run_id_job_discovery_runs'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_company_discovery_records'))
    )
    op.create_index(op.f('ix_company_discovery_records_company_id'), 'company_discovery_records', ['company_id'], unique=False)
    op.create_index(op.f('ix_company_discovery_records_discovery_run_id'), 'company_discovery_records', ['discovery_run_id'], unique=False)
    op.create_index('uq_company_discovery_records_observation', 'company_discovery_records', ['company_id', 'source_name', 'source_reference'], unique=True)

    op.add_column('companies', sa.Column('review_status', sa.String(length=32), server_default='pending_review', nullable=False))
    op.create_check_constraint(op.f('ck_companies_review_status'), 'companies', _in('review_status', REVIEW_STATUSES))
    op.add_column('companies', sa.Column('review_notes', sa.Text(), nullable=True))
    op.add_column('companies', sa.Column('reviewed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_companies_review_status', 'companies', ['review_status'], unique=False)
    op.execute("UPDATE companies SET review_status = 'verified'")  # pre-M5 rows were manual

    op.add_column('company_career_sources', sa.Column('review_status', sa.String(length=32), server_default='verified', nullable=False))
    op.create_check_constraint(op.f('ck_company_career_sources_review_status'), 'company_career_sources', _in('review_status', REVIEW_STATUSES))
    op.add_column('company_career_sources', sa.Column('detection_method', sa.String(length=50), nullable=True))
    op.add_column('company_career_sources', sa.Column('detection_details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False))
    op.create_check_constraint(op.f('ck_company_career_sources_detection_details_is_object'), 'company_career_sources', "jsonb_typeof(detection_details) = 'object'")


def downgrade() -> None:
    """Downgrade schema (rows using the new enum values must be removed first)."""
    op.drop_constraint(op.f('ck_company_career_sources_detection_details_is_object'), 'company_career_sources', type_='check')
    op.drop_column('company_career_sources', 'detection_details')
    op.drop_column('company_career_sources', 'detection_method')
    op.drop_constraint(op.f('ck_company_career_sources_review_status'), 'company_career_sources', type_='check')
    op.drop_column('company_career_sources', 'review_status')
    op.drop_index('ix_companies_review_status', table_name='companies')
    op.drop_column('companies', 'reviewed_at')
    op.drop_column('companies', 'review_notes')
    op.drop_constraint(op.f('ck_companies_review_status'), 'companies', type_='check')
    op.drop_column('companies', 'review_status')
    op.drop_index('uq_company_discovery_records_observation', table_name='company_discovery_records')
    op.drop_index(op.f('ix_company_discovery_records_discovery_run_id'), table_name='company_discovery_records')
    op.drop_index(op.f('ix_company_discovery_records_company_id'), table_name='company_discovery_records')
    op.drop_table('company_discovery_records')

    _swap_check("job_discovery_runs", "discovery_run_type", "run_type", OLD_RUN_TYPES)
    _swap_check("companies", "discovery_source", "discovery_source", OLD_DISCOVERY_SOURCES)
