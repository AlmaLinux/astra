from django.db import migrations

# Same checks as 0109, except created_at may change once, to its own UTC date, after the election
# has closed. anonymize_election() does this so the exact submit time stops linking ballots to voters.
_RESTRICT_UPDATE_COARSENING_SQL = """
CREATE OR REPLACE FUNCTION core_ballot_restrict_update() RETURNS trigger AS $$
BEGIN
    -- Append-only: forbid updates to any field other than superseded_by_id, and to created_at
    -- unless it is truncated to its UTC date on a closed or tallied election.
    --
    -- Supersession validity (self-reference, forward-only, same election/credential, cycles)
    -- is enforced by the DEFERRABLE constraint trigger `core_ballot_validate_supersession_trg`.
    IF NEW.election_id IS DISTINCT FROM OLD.election_id
        OR NEW.credential_public_id IS DISTINCT FROM OLD.credential_public_id
        OR NEW.ranking IS DISTINCT FROM OLD.ranking
        OR NEW.weight IS DISTINCT FROM OLD.weight
        OR NEW.ballot_hash IS DISTINCT FROM OLD.ballot_hash
        OR NEW.previous_chain_hash IS DISTINCT FROM OLD.previous_chain_hash
        OR NEW.chain_hash IS DISTINCT FROM OLD.chain_hash THEN
        RAISE EXCEPTION 'ballot rows are append-only (only superseded_by_id and created_at coarsening may be updated)';
    END IF;

    IF NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        IF NEW.created_at IS DISTINCT FROM (date_trunc('day', OLD.created_at AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')
            OR NOT EXISTS (
                SELECT 1 FROM core_election
                WHERE id = NEW.election_id AND status IN ('closed', 'tallied')
            ) THEN
            RAISE EXCEPTION 'ballot rows are append-only (created_at may only be truncated to its date after close)';
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# 0109's definition, restored on reverse.
_RESTRICT_UPDATE_STRICT_SQL = """
CREATE OR REPLACE FUNCTION core_ballot_restrict_update() RETURNS trigger AS $$
BEGIN
    -- Append-only: forbid updates to any field other than superseded_by_id.
    --
    -- Supersession validity (self-reference, forward-only, same election/credential, cycles)
    -- is enforced by the DEFERRABLE constraint trigger `core_ballot_validate_supersession_trg`.
    IF NEW.election_id IS DISTINCT FROM OLD.election_id
        OR NEW.credential_public_id IS DISTINCT FROM OLD.credential_public_id
        OR NEW.ranking IS DISTINCT FROM OLD.ranking
        OR NEW.weight IS DISTINCT FROM OLD.weight
        OR NEW.ballot_hash IS DISTINCT FROM OLD.ballot_hash
        OR NEW.previous_chain_hash IS DISTINCT FROM OLD.previous_chain_hash
        OR NEW.chain_hash IS DISTINCT FROM OLD.chain_hash
        OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'ballot rows are append-only (only superseded_by_id may be updated)';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0130_ballot_unique_previous_chain_hash"),
    ]

    operations = [
        migrations.RunSQL(_RESTRICT_UPDATE_COARSENING_SQL, _RESTRICT_UPDATE_STRICT_SQL),
    ]
