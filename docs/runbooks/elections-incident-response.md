# Elections runbook: incident response

## Purpose
Provide a repeatable, documented response for election incidents that can impact integrity, availability, or voter trust.

This runbook covers both technical failures (FreeIPA, email, database) and governance-impacting issues (credential leakage, suspected coercion, admin error).

## Prerequisites
- You have election admin permissions.
- You know how to contact:
  - The on-call maintainer (app and infrastructure)
  - Governance stakeholders for the election
  - The communications owner (who can send official notices)
- You can access logs and run management commands (if needed).

## Severity guide
- High: Integrity or privacy may be compromised, or voting is unavailable to many users.
- Medium: Limited user impact, workarounds exist.
- Low: Cosmetic issues, no integrity risk.

When in doubt, treat as High until proven otherwise.

## First response checklist (do this immediately)
1. Record the time, election name, and election ID.
2. Describe the symptoms and how they were detected.
3. Preserve evidence:
   - Screenshot relevant UI states.
   - Save error messages.
   - Capture log excerpts if you have access.
4. Decide whether to pause operations:
   - Avoid closing or tallying while an integrity incident is unresolved.
5. Notify the right people:
   - Maintainers for technical incidents.
   - Governance stakeholders for integrity or fairness issues.

## Incident scenarios and responses

### 1) Credential leakage or phishing
Examples:
- A voter posts their credential publicly.
- A phishing email asks voters to share their credential or nonce.

Actions:
1. Treat as High severity.
2. Communicate immediately: voters should not share credentials, receipts, or nonces.
3. If the leak is isolated:
   - Resend the credential to the affected voter if policy allows.
   - Ask them to submit a replacement ballot if they suspect compromise.
4. If the leak is widespread:
   - Consider extending the election to allow recovery.
   - Consider invalidating and rerunning the election if integrity cannot be assured.
5. Document all decisions.

### 2) FreeIPA outage or degraded FreeIPA performance
Impact:
- Starting the election may skip credential emails.
- Credential reminders may fail.

Actions:
1. If the election is not started: do not start until FreeIPA is stable.
2. If the election is open and users cannot log in or receive emails:
   - Extend the election.
   - Communicate the outage and the new deadline.
3. After recovery:
   - Resend credentials for impacted users.

### 3) Email delivery failure
Impact:
- Voters do not receive credentials or receipts.

Actions:
1. Check email provider status.
2. Do not end the election while email delivery is failing for many voters.
3. Extend the election if needed.
4. After recovery:
   - Resend credentials.
   - Provide voters guidance on verifying their receipt in the UI.

#### One person receives nothing (blacklisted address)

A permanent bounce or a spam complaint puts the address on Astra's blacklist, with no expiry. Mail to it then fails at once: the log shows `astra.email.ses.send_failed` with `exception_type=BlacklistedRecipientsError` and the address in `recipient_addresses`, and the post_office Log in the Django admin shows the same. The pages that send mail still answer as usual, so the person only sees that nothing arrives. After a complaint, password-reset mail alone is still sent; after a bounce, nothing is.

1. Find out why the address was listed: `python manage.py blacklist -s <address>` (via `astra-manage.sh` in production), or Blacklisted emails in the Django admin. The reason starts with `Complaint` or `Bounce`; an entry without a reason is treated as a bounce.
2. Make sure the person wants the mail and that the address accepts it (mailbox exists, not full, no block on our sender). Removing an address that still bounces or complains harms the SES account.
3. Remove the entry: `python manage.py blacklist -d <address>` (the address in lowercase), or delete the row in the admin.
4. Check SES's own account-level suppression list as well (SES console, Suppression list; or `aws sesv2 get-suppressed-destination --email-address <address>`). It blocks independently of Astra, including password resets after a complaint if the account suppresses complaints. Remove the address there with `aws sesv2 delete-suppressed-destination --email-address <address>`.
5. Mail that failed is not retried: ask the person to request it again, or resend it.

#### High volume of mail caused by strangers

`astra.security.mail.untrusted_volume_high` means that signups, resends, password resets and email changes together queued `MAIL_UNTRUSTED_VOLUME_ALERT_THRESHOLD` mails (300) within an hour. Nothing is refused. SES reviews or pauses accounts whose bounce or complaint rate climbs, and a pause also stops election credentials and password resets, so act before it does:

1. Check the bounce and complaint rates in the SES console (Reputation metrics).
2. In the post_office Email table, see which template and which recipients dominate. Many made-up addresses is an attack; a real surge of sign-ups is not.
3. For an attack, block the source ranges in Cloudflare. For signups, lowering `AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT` or setting `REGISTRATION_OPEN=False` also works.

### 4) Suspected ballot stuffing or abnormal voting patterns
Signals:
- Ballot submissions much higher than expected.
- Rapid repeated submissions for the same election.

Actions:
1. Treat as High severity.
2. Do not conclude or tally until reviewed.
3. Review the election audit log after the election closes (or gather internal logs if you have access).
4. Consider extending the election to allow investigation without forcing closure.
5. If integrity cannot be confirmed, plan for a rerun and communicate clearly.

### 5) Admin error (wrong election extended or concluded)
Actions:
1. Stop and document what happened.
2. If you extended the wrong election:
   - Extend again to correct the end time.
   - Communicate correction if voters may have seen the wrong deadline.
3. If you concluded the wrong election:
   - Closing is irreversible due to anonymization and email scrubbing.
   - Inform stakeholders immediately.
   - Create a replacement election and rerun voting.
4. Preserve the original election and audit log for transparency.
5. If the mistake is in the seats, quorum, eligible group, candidates or exclusion groups of an election that has already started, it cannot be fixed: those are locked once the election leaves `draft` (in the Vue editor, the Django admin and the models). Only the election name, description and URL and the candidates' description and URL can still be corrected, in the Django admin. For anything else, conclude and rerun as in step 3.

### 6) Tally failure
Actions:
1. Confirm whether the election is `closed` or `tallied`.
2. Capture the error message.
3. Do not modify data by hand.
4. Look the message up in the table under failure A of `elections-tally.md`. A refusal about the manifest or the start entry means the database was changed: do not retry, follow scenario 10.
5. Otherwise retry tally once from the election admin UI.
6. If it continues to fail, escalate to maintainers.

### 7) DDoS or abusive traffic
Signals:
- The site is slow or unreachable, or `astra-app@N` workers are saturated.
- Many requests from a few addresses or to a single path in the logs.

Actions:
1. Treat as High severity while an election is open.
2. Turn on Cloudflare "Under Attack" mode (Security > Settings) for the site, or add a rate-limit or block rule for the abusive path or address range.
3. Check that the origin only answers through Cloudflare (a direct request to the origin IP must time out). If it answers, the per-IP throttles can be bypassed: fix the firewall first.
4. If voters could not reach the site, extend the election (see `elections-extend.md`) and communicate the new deadline.
5. Keep the logs from the incident window (see "Where to find logs").

Many voters refused at login (HTTP 429 with "Too many login attempts") while the site is otherwise healthy means someone is spending the per-account failure budgets: the logs show a burst of `astra.security.auth.account_budget_exhausted` events and a client block (`astra.security.auth.client_budget_exhausted`, one per address block or, for IPv6, per /64 and per /48). An account block lasts 75 seconds from the last wrong password, and a client block 15 minutes. During an account block the owner still signs in from a browser holding the account's device cookie with the right password, but after one wrong password there has to wait for the block to end. A client block refuses everyone behind that address, except signed-in users re-entering their password and browsers holding a device cookie for the account they sign in to. An `astra.security.auth.account_daily_budget_exhausted` event means one account took 30 wrong passwords in 24 hours (`AUTH_RATE_LIMIT_ACCOUNT_DAILY_FAILURE_LIMIT`): slow guessing that stays under the short budget. That account then refuses password logins for 24 hours from the failure that tripped it, except from browsers holding its device cookie, so alert on every occurrence and contact the account's owner. Their first way out is "Email me a link to approve this browser", offered on the refused login: it lets that browser past the block, clears the login attempts counted against their address, and keeps their password, sessions and other browsers. They can also reset their password (a completed reset ends the block and gives the browser they reset from a fresh device cookie), or you can lift the block yourself with `python manage.py clear_login_block <username>` (logged as `astra.security.auth.account_block_cleared`, `reason=admin`). Voters holding a device cookie from an earlier login get through with the right password, and each completed login starts the daily count again. If the guesses keep coming, block the source range in Cloudflare (an IPv6 attacker is limited per /48, so block the /48), then ask affected voters to retry.

New members refused at registration (HTTP 429 with "Too many registration attempts") from many different addresses means the site-wide registration cap is spent: the logs show `astra.security.registration.global_cap_exhausted`, once per window, plus `astra.security.rate_limit.denied` events with `endpoint=register`. The cap is `AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_LIMIT` per `AUTH_RATE_LIMIT_REGISTRATION_GLOBAL_WINDOW_SECONDS` (100 per hour). It protects the SES bounce rate and FreeIPA, at the price that registration stays closed until the window ends for everyone but invitees signing up with their invited address. Check the stage users created in that window (many made-up addresses is an attack; a real surge of sign-ups is not), block the source ranges in Cloudflare, or raise the limit for a legitimate surge.

### 8) Database loss or corruption (restore from backup)
The production database is on Amazon RDS/Aurora, which keeps automated backups and supports point-in-time restore.

Actions:
1. Stop writes: `sudo systemctl stop astra-app@1 astra-app@2` (Caddy then serves errors rather than losing votes).
2. In the AWS console (RDS > the cluster > Actions > Restore to point in time), restore to a new cluster at the last known-good time. Never restore over the original.
3. Point `DATABASE_URL` in `/etc/astra/astra.env` at the restored cluster, then `sudo systemctl start astra-app@1 astra-app@2`.
4. Anything written after the restore time is lost: ballots, receipts and audit-log rows. For each open election, compare the ballot count with the audit log and Sentry or mail logs, decide with the governance stakeholders whether voters must re-vote, and extend the election to allow that.
5. Keep the damaged cluster until the review is finished.

### 9) Rekor unreachable, or an entry is not attested
Signals: `Rekor attestation failed for audit entry id=...` or `rekor.stale_entry_not_attested` in the logs; a public "Public log attempt failed" row in the audit log.

Actions:
1. Voting, closing and tallying are never blocked by this. Do not delay a close for it.
2. Check https://status.sigstore.dev and outbound HTTPS from the host. The hourly job retries each entry for about three days.
3. A start, close or tally entry must be signed within 6 hours of the event. If the outage will last longer, decide with the governance stakeholders whether to raise `ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS` (never beyond 7 hours, the verifier's limit) or to accept that this election will fail `verify-audit-log.py` and explain that publicly.
4. Entries the sweep gave up on: once Rekor is back, reset their failure counter as described under "Rekor Transparency Log Attestation" in `meek-stv-elections.md`. Never delete a checkpoint row.

### 10) The tally refuses because the manifest does not match, or a verifier reports `invalid`
Actions:
1. Treat as High. Do not retry the tally and do not edit rows to make the check pass.
2. Preserve evidence: a database snapshot, the application logs, both public JSON files, the verifier output.
3. Run the Rekor search by signer key ("Searching Rekor for a second close or tally" in `meek-stv-elections.md`). An entry signed by Astra's key that matches no published event is a possible forgery.
4. Review who had write access to the database. Treat it like exposure of the signing key.
5. Tell the governance stakeholders before publishing anything further about this election.

## Where to find logs
- App: `journalctl -u astra-app@1 -u astra-app@2 --since "1 hour ago"` on the host (journald only keeps the current boot unless persistent journaling is configured; rsyslog may keep older lines in `/var/log/messages*`).
- Caddy: `journalctl -u astra-caddy`.
- Errors and traces: Sentry.
- Outgoing mail: the post_office Email and Log tables in the Django admin.
- Election history: the election audit log in the UI.

## Emergency levers
- Stop new sign-ups: set `REGISTRATION_OPEN=False` in `/etc/astra/astra.env` and restart `astra-app@1` and `astra-app@2` one after the other.
- Give voters more time, or end voting: extend or close the election (`elections-extend.md`, `elections-close.md`). Closing is irreversible.
- Absorb abusive traffic: Cloudflare "Under Attack" mode or a rate-limit rule.
- Take the app offline: `sudo systemctl stop astra-app@1 astra-app@2`.

## Communications templates (short)

### Voter notice: extension
"Voting for <election name> has been extended to <new end time>. We extended the deadline due to <reason>. If you already voted, you may resubmit a replacement ballot before voting closes. Your latest ballot will be counted."

### Voter notice: incident under review
"We are investigating an issue affecting <election name>. Voting remains <available/unavailable>. We will share an update by <time>."

### Stakeholder notice: integrity concern
"We identified a potential integrity issue in <election name> at <time>. We have paused close/tally operations while we investigate. Next update by <time>."
