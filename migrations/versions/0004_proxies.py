"""copias proxy: no suman valor a la colección

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-11 14:40:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('inventory', sa.Column('proxy', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.drop_constraint('uq_inventory_slot', 'inventory', type_='unique')
    op.create_unique_constraint('uq_inventory_slot', 'inventory',
                                ['user_id', 'card_id', 'finish', 'condition', 'language', 'proxy', 'location_id'])


def downgrade() -> None:
    op.drop_constraint('uq_inventory_slot', 'inventory', type_='unique')
    op.create_unique_constraint('uq_inventory_slot', 'inventory',
                                ['user_id', 'card_id', 'finish', 'condition', 'language', 'location_id'])
    op.drop_column('inventory', 'proxy')
