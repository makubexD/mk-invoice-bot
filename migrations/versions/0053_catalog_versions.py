"""Every version of a catalog record, so a change can be looked at and undone (R-C27).

Expand only: the previous release neither reads nor writes the table or the function. A baseline version
of every record already there is written, so the first change after it has a "before".
"""

from __future__ import annotations

from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None

# One home for what a version holds: the row, and for a party its contacts, branches, categories and reps.
_SNAPSHOT_FUNCTION = """
CREATE OR REPLACE FUNCTION catalog_snapshot(p_kind text, p_id bigint) RETURNS jsonb
LANGUAGE sql STABLE AS
$$
    SELECT CASE
        WHEN p_kind = 'category' THEN
            (SELECT to_jsonb(c) FROM catalog_categories c WHERE c.id = p_id)
        WHEN p_kind = 'product' THEN
            (SELECT to_jsonb(p) FROM catalog_products p WHERE p.id = p_id)
        WHEN p_kind IN ('supplier', 'customer', 'vendor') THEN
            (SELECT to_jsonb(p) || jsonb_build_object(
                'contacts', coalesce((SELECT jsonb_agg(to_jsonb(c) ORDER BY c.id)
                                      FROM catalog_contacts c WHERE c.party_id = p.id), '[]'::jsonb),
                'branches', coalesce((SELECT jsonb_agg(to_jsonb(b) ORDER BY b.id)
                                      FROM catalog_branches b WHERE b.party_id = p.id), '[]'::jsonb),
                'category_ids', coalesce((SELECT jsonb_agg(pc.category_id ORDER BY pc.category_id)
                                         FROM catalog_party_categories pc WHERE pc.party_id = p.id),
                                         '[]'::jsonb),
                'rep_ids', coalesce((SELECT jsonb_agg(r.profile_id ORDER BY r.profile_id)
                                     FROM catalog_customer_reps r WHERE r.party_id = p.id), '[]'::jsonb))
             FROM catalog_parties p WHERE p.id = p_id AND p.kind = p_kind)
    END
$$
"""


def upgrade() -> None:
    """Create the versions table and the snapshot function, and store a baseline of each record."""
    op.execute(_SNAPSHOT_FUNCTION)
    op.execute(
        """
        CREATE TABLE catalog_versions (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL,
            record_id bigint NOT NULL,
            action text NOT NULL,
            actor text NOT NULL,
            at timestamptz NOT NULL DEFAULT now(),
            before jsonb,
            after jsonb NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX catalog_versions_record ON catalog_versions (kind, record_id, id DESC)")
    op.execute(
        "INSERT INTO catalog_versions (kind, record_id, action, actor, after) "
        "SELECT kind, id, 'baseline', 'system', catalog_snapshot(kind, id) FROM catalog_parties"
    )
    op.execute(
        "INSERT INTO catalog_versions (kind, record_id, action, actor, after) "
        "SELECT 'product', id, 'baseline', 'system', catalog_snapshot('product', id) FROM catalog_products"
    )
    op.execute(
        "INSERT INTO catalog_versions (kind, record_id, action, actor, after) "
        "SELECT 'category', id, 'baseline', 'system', catalog_snapshot('category', id) "
        "FROM catalog_categories"
    )


def downgrade() -> None:
    """Drop the table and the function."""
    op.execute("DROP TABLE catalog_versions")
    op.execute("DROP FUNCTION catalog_snapshot(text, bigint)")
