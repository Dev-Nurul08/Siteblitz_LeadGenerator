"""Contact groups: derived table business_contact_groups (docs/contact-groups.md)

Revision ID: 005_contact_groups
Revises: 004_lead_radar_strategy
Create Date: 2026-12-15

Creates one derived table; no existing table or value is changed. Downgrade drops it again (the rows are rebuilt by
scripts/contact_groups.py, so nothing is lost). Portable types only (JSON, not JSONB), so it runs on SQLite too.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '005_contact_groups'
down_revision: Union[str, None] = '004_lead_radar_strategy'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'business_contact_groups',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('business_id', sa.Integer(), sa.ForeignKey('businesses.id', ondelete='CASCADE'), nullable=False),
        sa.Column('unique_business_id', sa.Integer(), nullable=True),
        sa.Column('is_primary', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('contact_group', sa.Integer(), nullable=True),
        sa.Column('phone_state', sa.String(30), nullable=True),
        sa.Column('email_state', sa.String(30), nullable=True),
        sa.Column('social_state', sa.String(30), nullable=True),
        sa.Column('states', sa.JSON(), nullable=False),
        sa.Column('merge_reasons', sa.JSON(), nullable=False),
        sa.Column('phones', sa.JSON(), nullable=False),
        sa.Column('emails', sa.JSON(), nullable=False),
        sa.Column('socials', sa.JSON(), nullable=False),
        sa.Column('other_links', sa.JSON(), nullable=False),
        sa.Column('problems', sa.JSON(), nullable=False),
        sa.Column('personal_data', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('do_not_contact', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('rules_version', sa.String(30), nullable=False),
        sa.Column('computed_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_business_contact_groups_business_id', 'business_contact_groups', ['business_id'], unique=True)
    op.create_index('ix_business_contact_groups_unique_business_id', 'business_contact_groups',
                    ['unique_business_id'])
    op.create_index('ix_business_contact_groups_contact_group', 'business_contact_groups', ['contact_group'])


def downgrade() -> None:
    op.drop_index('ix_business_contact_groups_contact_group', table_name='business_contact_groups')
    op.drop_index('ix_business_contact_groups_unique_business_id', table_name='business_contact_groups')
    op.drop_index('ix_business_contact_groups_business_id', table_name='business_contact_groups')
    op.drop_table('business_contact_groups')
