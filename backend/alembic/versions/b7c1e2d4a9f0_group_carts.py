"""group carts (Task 21)

Revision ID: b7c1e2d4a9f0
Revises: fd0e9a73739c
Create Date: 2026-12-22 03:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b7c1e2d4a9f0'
down_revision: Union[str, Sequence[str], None] = 'fd0e9a73739c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('cart_groups',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('owner_id', sa.String(length=36), nullable=False),
    sa.Column('invite_code', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=12), server_default='open', nullable=False),
    sa.Column('order_id', sa.String(length=36), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("status IN ('open', 'ordered', 'disbanded')", name='ck_cart_groups_status'),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('invite_code')
    )
    op.create_index(op.f('ix_cart_groups_owner_id'), 'cart_groups', ['owner_id'], unique=False)
    op.create_index('uq_cart_groups_open_owner', 'cart_groups', ['owner_id'], unique=True,
                    postgresql_where=sa.text("status = 'open'"))
    op.create_table('cart_group_members',
    sa.Column('group_id', sa.String(length=36), nullable=False),
    sa.Column('user_id', sa.String(length=36), nullable=False),
    sa.Column('joined_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['group_id'], ['cart_groups.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('group_id', 'user_id')
    )
    op.create_index(op.f('ix_cart_group_members_user_id'), 'cart_group_members', ['user_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_cart_group_members_user_id'), table_name='cart_group_members')
    op.drop_table('cart_group_members')
    op.drop_index('uq_cart_groups_open_owner', table_name='cart_groups', postgresql_where=sa.text("status = 'open'"))
    op.drop_index(op.f('ix_cart_groups_owner_id'), table_name='cart_groups')
    op.drop_table('cart_groups')
