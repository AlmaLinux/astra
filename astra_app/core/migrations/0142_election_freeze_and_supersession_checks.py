from importlib import import_module

from django.db import migrations

# Defence in depth for what the attested start commits to. The application user owns the tables and
# can drop a trigger, so these stop mistakes and ordinary writes, not an attacker with DDL rights
# (see "Database-level guards" in docs/runbooks/meek-stv-elections.md).

# The check as 0141 left it, for the reverse.
_PREVIOUS_INSERT_CHECK_SQL = import_module("core.migrations.0141_ballot_insert_checks")._BALLOT_INSERT_CHECKS_SQL

# 0141's checks, plus: a ballot that replaces another (the application inserts it with superseded_by
# pointing at the ballot it replaces, then flips the pointers) must replace one of the same credential
# in the same election. The chained `supersedes` receipt fixes which receipt is replaced; the export
# cannot show that two receipts belong to one voter, because the credential is not public.
# submit_ballot holds the election row lock, so "current head" is stable for the insert.
_INSERT_CHECK_SQL = """
CREATE OR REPLACE FUNCTION core_ballot_check_insert() RETURNS trigger AS $$
DECLARE
    election_status text;
    election_chain_version integer;
    head text;
BEGIN
    SELECT status, chain_version INTO election_status, election_chain_version
      FROM core_election WHERE id = NEW.election_id;

    IF election_chain_version IS DISTINCT FROM 2 THEN
        RETURN NEW;
    END IF;

    IF election_status <> 'open' THEN
        RAISE EXCEPTION 'ballots can only be added to an open election';
    END IF;

    -- The first ballot extends the genesis hash the attested election_started entry carries.
    SELECT chain_hash INTO head FROM core_ballot WHERE election_id = NEW.election_id ORDER BY id DESC LIMIT 1;
    IF head IS NULL THEN
        SELECT payload ->> 'genesis_chain_hash' INTO head
          FROM core_auditlogentry
         WHERE election_id = NEW.election_id AND event_type = 'election_started'
         ORDER BY id LIMIT 1;
    END IF;
    IF NEW.previous_chain_hash IS DISTINCT FROM head THEN
        RAISE EXCEPTION 'a ballot must extend the current chain head';
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM core_votingcredential
         WHERE election_id = NEW.election_id AND public_id = NEW.credential_public_id AND weight = NEW.weight
    ) THEN
        RAISE EXCEPTION 'a ballot needs a credential of its election with the same weight';
    END IF;

    IF NEW.superseded_by_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM core_ballot
         WHERE id = NEW.superseded_by_id
           AND election_id = NEW.election_id
           AND credential_public_id = NEW.credential_public_id
    ) THEN
        RAISE EXCEPTION 'a ballot can only replace a ballot of the same credential';
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

# Once an election has left draft, what the count and the chain root rest on stays as it was. While it
# is open and has no election_started entry yet, the start itself is still writing them.
_FREEZE_SQL = """
CREATE OR REPLACE FUNCTION core_election_freeze_started() RETURNS trigger AS $$
BEGIN
    IF OLD.status <> 'draft' AND (
        OLD.status <> 'open'
        OR EXISTS (SELECT 1 FROM core_auditlogentry WHERE election_id = OLD.id AND event_type = 'election_started')
    ) AND (
        NEW.number_of_seats IS DISTINCT FROM OLD.number_of_seats
        OR NEW.quorum IS DISTINCT FROM OLD.quorum
        OR NEW.chain_version IS DISTINCT FROM OLD.chain_version
        OR NEW.config_manifest IS DISTINCT FROM OLD.config_manifest
    ) THEN
        RAISE EXCEPTION 'the seats, quorum, chain version and manifest of a started election cannot change';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS core_election_freeze_started_trg ON core_election;
CREATE TRIGGER core_election_freeze_started_trg
BEFORE UPDATE OF number_of_seats, quorum, chain_version, config_manifest ON core_election
FOR EACH ROW
EXECUTE FUNCTION core_election_freeze_started();
"""

_FREEZE_REVERSE_SQL = """
DROP TRIGGER IF EXISTS core_election_freeze_started_trg ON core_election;
DROP FUNCTION IF EXISTS core_election_freeze_started();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0141_ballot_insert_checks"),
    ]

    operations = [
        migrations.RunSQL(_INSERT_CHECK_SQL, _PREVIOUS_INSERT_CHECK_SQL),
        migrations.RunSQL(_FREEZE_SQL, _FREEZE_REVERSE_SQL),
    ]
