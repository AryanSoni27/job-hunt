"""m7 career crawler

Revision ID: 746989db41d8
Revises: dabbc7a4b994
Create Date: 2026-12-04 21:32:08.598111

- company_career_sources.crawl_rules (per-site CSS rules) + last_crawl_status
- job_discovery_runs.run_type += career_crawl
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '746989db41d8'
down_revision: Union[str, Sequence[str], None] = 'dabbc7a4b994'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RUN_TYPES_M6 = ("manual", "scheduled", "single_company", "single_source", "company_import",
                "company_discovery", "career_detection", "search_discovery")
RUN_TYPES_M7 = RUN_TYPES_M6 + ("career_crawl",)
CRAWL_STATUSES = ("succeeded", "empty", "blocked", "robots_disallowed", "js_required",
                  "unsafe_url", "failed")


def _swap_run_types(values: tuple[str, ...]) -> None:
    name = op.f("ck_job_discovery_runs_discovery_run_type")
    op.drop_constraint(name, "job_discovery_runs", type_="check")
    op.create_check_constraint(name, "job_discovery_runs",
                               f"run_type IN ({', '.join(repr(v) for v in values)})")


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('company_career_sources', sa.Column('crawl_rules', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False))
    op.add_column('company_career_sources', sa.Column('last_crawl_status', sa.String(length=32), nullable=True))
    op.create_check_constraint(op.f("ck_company_career_sources_crawl_status"), "company_career_sources",
                               f"last_crawl_status IN ({', '.join(repr(v) for v in CRAWL_STATUSES)})")
    op.create_check_constraint(op.f("ck_company_career_sources_crawl_rules_is_object"),
                               "company_career_sources", "jsonb_typeof(crawl_rules) = 'object'")
    _swap_run_types(RUN_TYPES_M7)


def downgrade() -> None:
    """Downgrade schema (career_crawl runs must be removed first)."""
    _swap_run_types(RUN_TYPES_M6)
    op.drop_constraint(op.f("ck_company_career_sources_crawl_rules_is_object"), "company_career_sources", type_="check")
    op.drop_constraint(op.f("ck_company_career_sources_crawl_status"), "company_career_sources", type_="check")
    op.drop_column('company_career_sources', 'last_crawl_status')
    op.drop_column('company_career_sources', 'crawl_rules')
