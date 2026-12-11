"""legalidad de cada carta por formato

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11 17:15:00
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Se rellena al abrir la ficha de cada carta o cuando la tarea de fondo vuelve a pedirla a Scryfall.
    op.add_column('cards', sa.Column('legalities', postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column('cards', 'legalities')
