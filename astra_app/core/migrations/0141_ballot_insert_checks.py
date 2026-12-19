from django.db import migrations, models

# Defence in depth for elections on chain version 2 (the only ones with an attested genesis to
# check against). The application user owns the table and can drop a trigger, so this stops
# mistakes and malformed rows. It does not stop a writer who can read the credential public ids
# (the application session can) from inserting a row that satisfies every check, nor an attacker
# with DDL rights.
# submit_ballot holds the election row lock, so "current head" is stable for the insert.
_BALLOT_INSERT_CHECKS_SQL = """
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

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS core_ballot_check_insert_trg ON core_ballot;
CREATE TRIGGER core_ballot_check_insert_trg
BEFORE INSERT ON core_ballot
FOR EACH ROW
EXECUTE FUNCTION core_ballot_check_insert();
"""

_BALLOT_INSERT_CHECKS_REVERSE_SQL = """
DROP TRIGGER IF EXISTS core_ballot_check_insert_trg ON core_ballot;
DROP FUNCTION IF EXISTS core_ballot_check_insert();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0140_scrub_election_mail_run_recipients"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="ballot",
            constraint=models.UniqueConstraint(fields=("election", "ballot_hash"), name="uniq_ballot_election_ballot_hash"),
        ),
        migrations.RunSQL(_BALLOT_INSERT_CHECKS_SQL, _BALLOT_INSERT_CHECKS_REVERSE_SQL),
    ]
