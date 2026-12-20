# Elections runbook: close an election

## Purpose
Close an open election so no further ballots can be submitted, anonymize voting credentials, and publish the ballots.

Closing is irreversible in two ways. It anonymizes credentials (sets `freeipa_username` to `NULL` on all credential rows) and scrubs election-related emails from the mail system. It also publishes: from the moment of close, the ballots ledger (every ranking with its weight, without names) and the public audit log are available to everyone, whether or not the election is tallied. For a small electorate read "Operator Guidance: Privacy in Small Elections" in `meek-stv-elections.md` before closing, not before tallying.

## Prerequisites
- You have election admin permissions in Astra.
- The election status is `open`.
- You have confirmed it is appropriate to end voting now (scheduled end time reached, or an incident requires early closure).
- You have a communication plan for voters if voting is ending earlier than expected.

## Safety notes
- Closing sets the election status to `closed` and sets the election end time to "now".
- Closing performs irreversible cleanup:
   - Voting credential usernames (`freeipa_username`) are set to `NULL`; credential rows are retained for chain-of-custody.
  - Election-related emails (credential and receipt emails) are deleted from the email queue/history.
- After close, credential rows still exist but carry no username (`freeipa_username = NULL`).

## What is and is not scrubbed at close

Closing atomically runs anonymization. The following are the precise fields and records removed:

| Category | What is removed |
|---|---|
| `VotingCredential` rows | `freeipa_username` set to `NULL`; rows retained for chain-of-custody. `public_id` and `weight` are preserved. |
| Vote-submit throttle rows | The per-voter rate-limit rows for this election are **deleted**; they would otherwise keep each voter's first submit time of their last throttle window. |
| `Email` records | All `Email` rows where `context["election_id"]` matches the election ID are **deleted**. This covers credential-delivery and vote-receipt emails issued by the current implementation. Legacy credential emails composed as plain `message`/`html_message` with the credential link are also deleted. |

The following are explicitly **not** scrubbed:

| Category | Why retained |
|---|---|
| `Ballot` rows (ranking, hashes, chain) | Required for tally and the public cryptographic audit trail. At close, `Ballot.created_at` is truncated to its UTC date, so these rows no longer carry the exact submit time (see the runbook section "Ballot Privacy Model"). `Ballot.credential_public_id` is kept: anyone holding a copy of a voter's credential email can still find that voter's ballot rows after close. |
| `AuditLogEntry` records | Audit log is append-only and retained for accountability; only the timestamps of `ballot_submitted` and `quorum_reached` rows are truncated to the UTC date. |

The private `election_anonymized` audit event (visible only to admins) records:
- `credentials_affected`: count of credentials affected by close-time credential cleanup.
- `emails_scrubbed`: count of email records deleted.
- `scrub_anomaly`: `true` if fewer emails were scrubbed than credentials affected (warranting review).
- `scrubbed_fields`: stable list of field names/categories that were scrubbed.

The private `election_closed` payload records `voters_unreached` next to `emails_scrubbed`: the number of voters due a credential who had no delivered (`sent`) credential email when the close deleted the mail store. A voter is due one when any credential email (start, reminder or single resend) names them, or when a start or reminder run never queued theirs (recipient `pending` or `failed`); a delivered email from any of those paths reaches the voter. Voters skipped for having no address are not counted (the start record reports them). It is a count only, kept out of the public export. A non-zero count also logs an `astra.election.undelivered_credentials` error with the `election_id` and `unreached_voters`; those voters never got a credential and cannot be sent one after the close. The Conclude dialog shows the current count so you can resend their credentials or wait for post_office's retries first; it warns and does not block, as a scheduled close cannot be blocked either.

## Procedure

### 1) Pre-close checks
1. Open the election detail page.
2. Confirm the election you are operating on:
   - Election name
   - Election ID (from the URL)
   - Current status: `open`
3. Confirm you are not closing early by mistake:
   - Check the current time.
   - Compare against the configured end time.
4. Review participation (if visible):
   - Check whether quorum is met. A manual close does not skip this check: if quorum is unmet, the Conclude dialog shows the shortfall and the server refuses to close until you tick "I confirm that I want to conclude without quorum" (the API field is `confirm_without_quorum`). Prefer extending the end date (see the extend runbook) over concluding below quorum.
   - Note any anomalies (unexpected ballot volume, reports of issues).
   - The end date is advisory: voting stays open after it until someone concludes the election (or the automatic end closes it with quorum met), and the vote page tells voters that "Voting was scheduled to end at X and is still open".
5. Check for active incidents:
   - If there are unresolved credential leaks, phishing, or system outages, consider extending rather than closing.

### 2) Close the election from the UI
1. On the election detail page, click `Conclude Election`.
2. In the confirmation modal:
   - Read the consequences carefully.
   - If quorum is unmet, tick the quorum confirmation. It applies to the close and, unless you skip the tally, to the tally too.
   - If you want to close but not tally immediately, select the "Close election, but do not tally votes" option.
   - Complete the typed confirmation requirement (type the election name exactly; the ID is not accepted).
3. Submit the form.
4. The page refreshes. If the tally failed, an "Election closed" dialog first explains why (see failure case B).

### 3) Confirm close completed
1. Refresh the election detail page.
2. Confirm status is now `closed` (or `tallied` if tally ran).
3. Confirm the audit log becomes available:
   - Click `View audit log`.
   - Look for the public "Election closed" event. Election managers also see the private "Election anonymized" event, which is not shown to other viewers.
4. Confirm the public ballots file exists: `/elections/<id>/public/ballots.json` redirects to the stored file
   (it is written right after the close commits; ballots are final at close). If it serves JSON directly instead,
   the storage write failed; the file is retried at tally, or run `manage.py regenerate_election_artifacts <id>`.
5. Confirm the entry was attested. Download `/elections/<id>/public/audit.json` and check that the `election_closed` event has a `timestamping` block with a Rekor entry. If it has none, the hourly sweep retries; if it is still missing after 5 hours, treat it as an incident: after 6 hours the sweep refuses to sign it and the election is `invalid` for `verify-audit-log.py`.

## Rollback or abort guidance
- Closing is not reversible.
- Do not attempt to "re-open" an election in production.

If you closed by mistake:
1. Stop and document what happened (time, who acted, why).
2. Inform stakeholders that the election was closed in error.
3. Create a new election to re-run voting, and communicate clearly that the prior election is invalid.
4. Keep the original election and audit log intact for transparency. If the election must disappear from the site, use the Django admin action `Hide election(s) from users` on a closed or tallied election. It only changes the status to `deleted`: the ballots, credentials, stored files and audit log are kept, and a private `election_hidden` audit event records who did it. A hidden election returns 404 everywhere, including its public ballots and audit exports and the ballot receipt check. Elections cannot be hard-deleted once started.

## Failure handling

### A) Close fails with an ElectionError
Possible causes:
- Election is not `open`.
- Quorum is not met and the confirmation was not given ("Quorum is not met: N of M required voters have voted").
- A database or validation error occurred.

Actions:
1. Read the error message shown in the UI.
2. Confirm the election status is still `open`.
3. Retry once.
4. If it fails again, stop and escalate.

### B) Close succeeded, but tally failed
The UI will show an "Election closed" dialog: "The election was closed, but the tally failed: ..."

Actions:
An election with no ballots is closed but never tallied ("The election has no ballots"); that is expected, and confirmation does not override it.

1. Do not attempt to re-open the election.
2. Capture the exact error message.
3. Run tally later using the tally runbook's manual admin UI path.
4. If you must publish results on a timeline, communicate that tally is delayed while the issue is investigated.

### C) Voters report they can still vote after close
Actions:
1. Confirm the election status in the UI.
2. If status is not `closed`, the close operation did not complete; retry close.
3. If status is `closed` but the vote page is still usable, treat this as a high-severity incident and escalate immediately.
