# Elections runbook: start an election

## Purpose
Start a draft election, issue voting credentials, and send credential emails to eligible voters.

Starting an election is a high-impact operation. It sets the election status to `open`, sets the published start time to the current time, and sends credential emails.

## Credential lifecycle policy
- Credentials are created only when the election transitions from `draft` to `open`.
- Credential `weight` is frozen at issuance time and is not updated later.
- Credential rows are anonymized (username link removed) when the election leaves `open`; rows are retained for chain-of-custody.
- Credential resend can only reuse existing credentials; it cannot mint missing ones.

Once started, the number of seats, quorum, eligible group, candidates (usernames and nominators) and exclusion groups are locked everywhere, including the Django admin. Only the election name, description and URL and the candidates' description and URL can still be edited afterwards, from the Django admin. Check the pre-flight list carefully: a mistake in the locked fields means concluding and rerunning the election.

## Prerequisites
- You have election admin permissions in Astra (can create and manage elections).
- You have a stable connection to FreeIPA (user lookup, email addresses, timezones).
- Outbound email delivery is working (SES or configured SMTP) and queues are healthy.
- You have the election details finalized:
  - Election name, description, URL
  - Number of seats
  - Planned end date and time (UTC)
  - Quorum configuration (turnout requirement)
  - Candidate list and any exclusion groups
- You have a communication plan if emails fail or eligibility changes after start.

## Procedure

### 1) Pre-flight checklist (do this before clicking Start)
1. Open the election draft in the UI:
   - Go to `Elections`.
   - Open the draft election.
   - Click `Edit`.
2. Confirm the candidate list is correct.
   - Verify candidate usernames are correct.
   - Verify nomination information if shown.
3. Confirm exclusion groups (if used):
   - Group names are clear.
   - The candidate list in each group is correct.
   - `max_elected` matches the intended policy.
   - Each candidate is in at most one group (overlaps are refused; model an intersection as its own group).
   - If the start dialog warns that the limits allow fewer winners than seats, those seats will stay vacant.
4. Confirm eligibility assumptions:
   - The eligible group is correct (if configured).
   - Minimum membership age is correct.
5. Confirm the voting window:
   - Start time will become "now" when you start the election.
   - End time is set to the intended close time. The election editor takes start and end in UTC and shows your own time below each. A draft whose end has passed cannot start: the editor says so and offers no start until the end is changed.
6. Confirm the credential email template:
   - Use the email preview in the election editor.
   - Verify the subject and body mention the correct election name and dates.
   - Verify the email uses the correct term "quorum" (not "quota") when describing turnout.
7. Confirm support readiness:
   - Identify who will handle voter support during the election window.
   - Prepare a short help response for "I did not get my credential".
8. Confirm attestation is configured: `ELECTION_REKOR_ENDPOINT` and `ELECTION_REKOR_SIGNING_KEY` are set in `astra.env`. Without them the election starts unattested and its audit log says so publicly, for good.
9. Remember what starting commits to: the candidates' tie-break identifiers are drawn at the moment you start (a lot nobody can choose) and written into the manifest together with the seats, quorum, candidates, exclusion groups and the algorithm name, version and parameters; the manifest is published in the audit log and signed into Rekor, and none of it can be corrected afterwards.

### 2) Start the election
1. Open the election detail page and, in the Actions card, click "Start election". (The edit page offers the same action.)
2. Review the "Start election?" preview, then click "Start election & send credentials".
3. Wait for the progress dialog to report "Election started" and the credential emails as queued. Opening the election does three things in one step: it fixes and publicly records the configuration (the `election_started` audit entry, attested to Rekor when configured), issues the credentials, and records every voter who is owed an email. The mail runner (`process_mail_runs`, every few seconds) then queues the emails and, when every voter has been handled, records the delivery counts in a private `election_credentials_delivered` entry and announces the election. A deploy or restart only pauses it; the next tick carries on from the voters still pending, so you never need to re-trigger a start.
4. If the runner fails `MAIL_RUN_MAX_FAILED_PASSES` passes in a row (default 20, about two minutes), it gives up on the run: the dialog reports the delivery as stopped and an `astra.mail_run.failed` error is logged with the `run_id`. The election stays open, its start is already recorded and its credentials are issued; only the remaining emails, the delivery counts and the announcement are outstanding. Fix the cause (usually visible in the logs just before the alert), then resume with `manage.py requeue_mail_run <run_id>` (via `astra-manage.sh` in production). Only the voters still pending are emailed and credentials are not issued again. A FreeIPA outage while the run delivers does not count towards that limit: voters whose account cannot be looked up stay pending (they are not marked skipped), the run waits (one `astra.mail_run.waiting_for_freeipa` warning per 15 minutes) and resumes by itself when FreeIPA answers again, however long that takes. "Skipped (no email address)" only ever means the account has no address.
5. If the dialog reports failed emails, do not ignore it. If it stays at 0% for more than a minute, check that the `astra-process-mail-runs.timer` is running (`systemctl list-timers 'astra-*'`).

### 3) Verify the election opened
1. Open the election detail page.
2. Confirm:
   - Status shows `open`.
   - Voting window shows the intended end date.
3. Confirm the `Vote` button is visible to an eligible test account.
4. Confirm an audit log entry exists for the start event:
   - Go to `View audit log` (only visible after close/tally). For start validation, rely on the start success message and admin visibility.
5. Within an hour of starting, check the application log for `Rekor attestation failed` and `rekor.stale_entry_not_attested`. An `election_started` entry that is not attested within 6 hours is never signed (see the incident runbook).

### 4) Spot-check credential delivery
1. In the election detail page, use `Send reminder` (single user) for one or two known users.
2. Confirm those users receive the email.
3. Confirm the vote link works and the credential autofill behavior matches expectations.
4. If resend reports missing credentials, do not attempt out-of-band issuance. Investigate why the start transition did not create credentials and resolve before continuing operations.

### 5) Remind those who haven't voted
While the election is open, `Remind N voters` in the Actions card emails the voting reminder, with each voter's credential, only to pending voters: those with no ballot yet. The button is not shown once everyone has voted. Astra shows how many voters that is, never which ones, and cannot be asked about a single voter. The option disappears at close, because anonymization removes the usernames from the credentials. Anonymization does not remove `Ballot.credential_public_id`, so anyone who holds a copy of a voter's credential or receipt email can still find that voter's ballot after close.

### 6) Emails to voters after the start
The election page sends three emails, each stored as an email template:

| Email | Template | Can be sent |
| --- | --- | --- |
| Voting invitation | `election-voting-credential` (or the election's saved voting email) | while open |
| Voting reminder | `election-voting-reminder` | while open |
| Results | `election-concluded` | once the votes are counted |

No email goes out by itself after the start, and after the close no email may contain or promise a voting credential.

An election manager sends these as stored. Writing or changing the text, and editing, renaming or deleting the three templates, needs the system email template permission (`astra.change_system_email_template`). Check the stored texts before an election: what is stored is what goes out.

On the election page, a stored text that `{% extends %}` a template other than the ones Astra is configured with (the email layout among them), or that names its parent with a variable or filter, is sent only with that permission, because others can edit the parent. The start does not make this check, so check the invitation's parents before starting.

## Rollback or abort guidance
Starting an election cannot be "undone" cleanly:
- Emails cannot be unsent.
- The election is now open and may receive ballots.

If you started the wrong election or started too early:
1. Immediately communicate in the expected channel (website notice, mailing list, etc.).
2. Decide whether to:
   - Let voting continue (if the mistake is minor), or
   - Conclude the election early and create a corrected replacement election.
3. If you conclude early, include the reason in the public explanation and retain the audit trail.

Do not try to repair this by editing the database directly in production. If a correction requires data changes, escalate to maintainers and document the full timeline.

## Ballot receipts and security model

Each voter receives a credential containing a `credential_public_id`. When a ballot is submitted, Astra issues a **ballot receipt** consisting of:
- `ballot_hash`: a hash of the election ID, credential public ID, ranking, weight, and a random nonce.
- `nonce`: a single-use random value included in the hash input (not stored after submission).
- `chain_hash`: the running chain hash that links this ballot into the append-only ballot chain.

**Inclusion verifiability**: a voter who keeps their credential, ranking, weight and receipt can run `verify-ballot-chain.py` after close to confirm that their ballot is in the published chain with the ranking and weight they cast. Recomputing the receipt hash alone (`verify-ballot-hash.py`) only shows the receipt is self-consistent.

**Coercion resistance is not provided**: a voter who discloses their credential, ranking, and nonce to a third party allows that party to verify how they voted. The system does not implement mechanisms to deny or obscure a submitted ranking. Operators should inform voters that their ballot receipt is private and should not be shared.

**Re-voting**: credentials are not single-use. A voter can submit a new ranking while the election is open; each new submission creates a new ballot entry superseding the previous one. The audit chain includes all ballot entries and the final ballot per credential is the one used in tallying.

## Failure handling

### A) "Election started" but many emails were skipped
Likely causes:
- Users missing email addresses in FreeIPA
- Users not found in FreeIPA

Actions:
1. Review the UI message counts. "Queued" means the email is in the mail queue, not delivered; the dialog also counts the ones delivered, still waiting for delivery (post_office retries them for up to about 3 hours) and failed (out of retries; nothing sends them again), alongside the skipped and failed-to-queue voters. A finished run stays on offer for an hour until acknowledged. Credential emails not delivered by the time the election closes are lost (see the close runbook).
2. For high skip counts, pause and assess whether the election should remain open.
3. Fix missing emails in FreeIPA if appropriate.
4. Use `Send reminder` for affected users after fixes.

### B) "Election started" but many emails failed
Likely causes:
- Email provider outage
- Template rendering errors
- Network or FreeIPA lookup errors

Actions:
1. Check email service health.
2. If failures are widespread, consider concluding the election and restarting later with a new election.
3. If failures are limited, retry via `Send reminder` once the issue is resolved.

### C) FreeIPA is unavailable
Actions:
1. Do not start the election until FreeIPA is stable. Starting without FreeIPA will likely skip or fail many emails.
2. If the election is already started, prioritize restoring FreeIPA, then resend credentials.

### D) Voter reports "I never received a credential"
Actions:
1. Confirm the voter is eligible.
2. Ask them to check spam/junk.
3. Use `Send reminder` for their username.
4. If the user has no email on file, fix the email in FreeIPA (if policy allows) and resend.
5. If the user has no credential row, treat this as an incident. Credentials are only created at start and should not be created later.
