"""imagen de la cara de atrás de las cartas de dos caras

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11 14:10:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('cards', sa.Column('image_back', sa.Text(), nullable=True))
    # Las cartas con dos caras ya guardadas se vuelven a pedir a Scryfall (la tarea de fondo
    # completa las cartas con complete = false) para rellenar la imagen de atrás.
    op.execute("UPDATE cards SET complete = false WHERE name LIKE '% // %'")


def downgrade() -> None:
    op.drop_column('cards', 'image_back')
