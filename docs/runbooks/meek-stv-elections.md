# Astra Meek STV Elections: Auditor Runbook

This runbook documents how Astra election behavior is implemented in code for Meek STV elections, voter and candidate eligibility, ballot integrity, quorum, and publication.

## 1. Overview

Astra counts elections by the PR Foundation's Reference Meek Rule, which uses the 9-decimal arithmetic New Zealand enacted, plus exclusion groups handled by Hill's published constraint rule (section 7). The algorithm label for version 2.0 is `Meek STV (PR Foundation reference rule, with exclusion groups)`; tallies produced by earlier code carry version 1.0 and the label `Meek STV (High-Precision Variant)` (section 7k). The count is `tally_meek`; its label and version are published in tally output (`tally_result["algorithm"]`). Each version has a page for voters and auditors: `/elections/algorithm/1.0/` and `/elections/algorithm/2.0/`.[^fn1][^fn2][^fn3]

## 2. Election Lifecycle

### Creation and draft

Election workflows are exposed under `/elections/...` endpoints, including edit, vote, conclude, extend, public exports, audit log, and ballot verification.[^fn5]

Draft editing is handled by `election_edit`. Saving draft data stores/updates the election with `status = draft`.[^fn6]

### Open

Starting an election calls `election_start_api` (`/api/v1/elections/<id>/start`), from the Start action on the election detail page's Actions card or on the edit page. On start, Astra:

- Locks the election row.
- Refuses to start (listing every reason, with no credentials issued) if the definition could not be tallied: the end date is not in the future, there are more than 10,000 seats, an exclusion group's maximum is higher than the number of seats or lower than 1, or a candidate is in more than one exclusion group (the editor rejects all three when saving).
- Sets `start_datetime` to `timezone.now()` before validating and issuing credentials, for a scheduled start too (which may run hours or days after the configured date), so credentials, later eligibility readers and the start entry's `transitioned_at` all use the actual open time. The configured date is kept as `scheduled_for` in the `election_started` entry.
- Issues voting credentials.
- Draws the tie-break lot: every candidate's `tiebreak_uuid` is replaced by a fresh random UUID, after all checks have passed and before the manifest is built, so the lot is attested in the manifest and cannot be steered while the election is a draft (7f).
- Builds the config manifest (see "Config manifest and chain version" in section 5), stores it on the election with `chain_version = 2` in the same write that sets `status = open`, and derives the chain's genesis hash from it.
- In the same transaction, writes a public `election_started` audit event that includes `genesis_chain_hash`, the config manifest and its digest, `chain_version` and the Rekor signer public key, and attests it to Rekor, and records the start mail run that owes every voter a credential email. The runner can only see that run after the commit, so the start is recorded and attested before any credential email is queued.[^fn7] The attestation is best effort: a Rekor outage never blocks the start (the attempt is bounded by `ELECTION_REKOR_TIMEOUT_SECONDS` x (`ELECTION_REKOR_RETRY_COUNT` + 1) and runs inside the start request), and the hourly sweep retries it (see "Rekor Transparency Log Attestation"). If Rekor is not configured, the start also writes a public `rekor_attestation_disabled` entry and logs a warning.
- When the start mail run has handled every voter, the runner records the delivery counts (`eligible_voters`, `emailed`, `skipped`, `failures`) in a private `election_credentials_delivered` entry and announces the open election.

#### Immutability after start

Once an election leaves `draft`, everything that decides the count or the electorate is frozen in the models themselves, so it holds for the Django admin and any other caller, not just the Vue editor:

- `Election`: `start_datetime`, `number_of_seats`, `quorum`, `eligible_group_cn`, the `voting_email_*` snapshot, `chain_version`, `config_manifest` and the status refuse changes. The status only moves forward (never back to `draft`, and a `closed` or `tallied` election never to `open`), and `deleted` is terminal: nothing can follow it, so a soft-deleted election cannot be reopened. Soft-deleting (the Django admin action "Hide election(s) from users", closed or tallied elections only) never removes credentials, ballots, files or audit rows. `delete()` is refused. `end_datetime`, the auto flags and the tally and artifact fields stay writable because the lifecycle code writes them; the admin shows them read-only.
- `Candidate`: no adds, deletes, or changes to `freeipa_username`, `nominated_by`, `tiebreak_uuid` or `election`. `description` and `url` stay editable.
- `ExclusionGroup` and `ExclusionGroupCandidate`: no adds, changes or deletes, including through the `candidates` M2M manager.

Every write takes the parent election row lock, so a concurrent start cannot slip between the check and the write. Queryset `update()`/`delete()` and raw SQL skip the model guards; the admin therefore has no bulk delete action for elections or exclusion groups. These model guards are application-level only. The one exception is a database trigger (`core_election_freeze_started`, migration 0142) that refuses to change `number_of_seats`, `quorum`, `chain_version` and `config_manifest` of an election once it has left `draft`, with no exception (the start writes the manifest in the same `UPDATE` that opens the election). Like every trigger, it is defence in depth (see "Database-level guards" in section 5): a database writer can still alter other rows, which is what the published audit artifacts and Rekor attestations are for.

The Vue editor only opens drafts. For a started election the Django admin is the only place to correct what voters see: it allows editing the election `name`, `description` and `url` and the candidates' `description` and `url`, and nothing else (all other fields, the candidate and exclusion-group inlines, and election deletion are read-only or hidden). `tally_result`, the public artifact files and `artifacts_generated_at` are never editable in the admin, at any status.

Voting routes are available at `/elections/<id>/vote/` (page) and `/api/v1/elections/<id>/vote/submit` (ballot submission API). The vote page returns a 410 closed template for `closed`/`tallied` elections.[^fn8][^fn9]

### Close

`election_conclude_api` calls `close_election` (and optionally `tally_election` unless `skip_tally` is set).[^fn10]

`close_election` requires `status == open`, sets `status = closed`, sets `end_datetime = now`, scrubs election-linked credential/receipt emails, anonymizes election credentials (sets `VotingCredential.freeipa_username = NULL`), finishes the election's unfinished start and reminder mail runs, scrubs their recipients and truncates the private ballot-submission and `quorum_reached` timestamps to the date, and records a public `election_closed` event including `chain_head` and cleanup counters.[^fn11]

### Tally

`tally_election` requires `status == closed`, runs Meek tally, saves `tally_result`, and sets `status = tallied`.[^fn12] For a version 2 election it first checks that the stored manifest is the one the `election_started` entry committed to (its digest and genesis hash, and, when the entry was attested, the digest Rekor holds for it) and refuses to tally on a mismatch: the election stays `closed` and an operator has to find out who changed what.

The tally writes its `tally_round` and `tally_completed` public audit entries and nothing else is published separately: `public-audit.json` is built from the audit log on request, so it always contains them, and any Rekor attestation that arrives later (or a late `rekor_attestation_failed` row) appears in it as soon as the row is written.[^fn13]

### Publish

Public artifact endpoints are available only for `closed`/`tallied` elections.[^fn14][^fn15]

- `public-ballots.json` is final the moment the election closes, so it is stored as a file right after the close commits (if that storage write fails, the tally stores it as a fallback, and `manage.py regenerate_election_artifacts` rebuilds missing files). The endpoint redirects to the stored file whenever one exists and otherwise serves the export built live from the database, cached.
- Elections 1 and 2 (chain version 1, algorithm 1.0) were published with the 1.0 file format: only `ballots` and `chain_head`, without `election_id`, `chain_version`, `chain_root_kind` or `genesis_hash`. The current `verify-ballot-chain.py` rejects that shape ("Do not trust this export"), and the download URL keeps serving the stored file. After deploying the current code, rebuild both once with `manage.py regenerate_election_artifacts 1 2` (same ballots; added `ranking_candidate_ids`, `supersedes` and the root fields; rows in id order). Copy the two old files aside first, since a file that has been public for months changes; the 1.0 algorithm page says the files were rebuilt. The rebuilt files verify against the attested start and close like any chain version 1 export.
- `public-audit.json` is never stored. It changes after close (tally entries, attestations), so the endpoint builds it live and caches the result keyed by the election's newest public audit row and its number of attested rows; any new row or new attestation produces a fresh build. Elections tallied by code older than 2026-12-19 keep their old stored `public-audit.json` file in storage, but the endpoint no longer redirects to it: it serves the live export, which includes the tally entries.
- Both endpoints send `Cache-Control: public, max-age=60`, so a CDN or browser may serve a copy up to a minute old (after a late attestation, for example).
- Besides `algorithm` and `audit_log`, `public-audit.json` carries an `election` object with `number_of_seats`, `quorum` and `exclusion_groups` (`public_id`, `name`, `max_elected`, `candidate_ids`) and, for chain version 2, the full config manifest (candidates with their `tiebreak_uuid`, rule parameters). With `public-ballots.json` (each ballot's `ranking_candidate_ids`, `weight`, `supersedes` and `superseded_by`; the counted ones are those with `is_counted`) these are everything the count reads. For a version 2 election `verify-ballot-chain.py` checks that the ballots are chained and that the counted set is the one the chain implies, and that the winners in `tally_completed` are manifest candidates and no more than the seats; it does not rerun the count. `verify-tally.py` does: it recounts a 2.0 election from these two files, written independently of `tally_meek`, and checks every published step against the rule (section 9); Droop `meek-prf` reproduces the count independently too (section 7h). The fields are frozen once the election starts.

## 3. Voter and Candidate Eligibility

Eligibility uses a reference datetime:

- Draft elections: `reference = max(start_datetime, now)`.
- Other statuses: `reference = start_datetime`.[^fn16]

Membership age cutoff is `reference - ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS`.[^fn17]

Eligible voting weight is built from:

- Individual memberships: vote-bearing, enabled, individual category.
- Organization memberships: vote-bearing, enabled, organization category, represented by the org representative username.
- Memberships must be active at reference time and old enough per cutoff.[^fn18][^fn19]

If `eligible_group_cn` is set on the election, eligible voters are filtered to recursive FreeIPA group members (including nested groups).[^fn20][^fn21]

Vote weight for a user is the sum of vote-bearing eligible membership lines returned by eligibility breakdown logic.[^fn22]

Candidate and nominator validation applies committee disqualification using `FREEIPA_ELECTION_COMMITTEE_GROUP`. Candidates are filtered against this, and nominations are validated separately.[^fn23][^fn24]

Candidate eligibility can be restricted by `eligible_group_cn`; nominator eligibility explicitly ignores this group restriction (`eligible_group_cn=""`).[^fn25]

## 4. Ballot Casting and Receipts

Vote submission requires:

- Authenticated user.
- Open election.
- Signed CoC.
- Rate-limit pass.
- Credential ownership check and active-membership re-check.[^fn26][^fn27][^fn28][^fn82][^fn83]

Payload parsing requires `credential_public_id` and non-empty ranking, with support for JSON ranking arrays and no-JS username-based ranking fallback mapped to candidate IDs.[^fn29]

`submit_ballot` enforces:

- Election must be open.
- Credential must exist for election.
- Ranking validation (`_MAX_RANKING_SIZE=500`, no invalid candidate IDs, no duplicates).[^fn30][^fn31]

Ballot receipt hash input includes `(election_id, credential_public_id, ranking, weight, nonce)` serialized as canonical JSON (`sort_keys=True`, compact separators) then SHA-256.[^fn32][^fn33]

`nonce` is random (`token_hex(16)`), used in hash generation, and intentionally not stored.[^fn34]

Ballot chaining uses previous chain head (or election genesis) and stores both `previous_chain_hash` and `chain_hash` on ballot rows.[^fn35]

If a credential re-votes, Astra supersedes prior final ballot by pointer flips so only one final counted ballot remains for that credential.[^fn36][^fn37]

Submission writes a private `ballot_submitted` audit event and returns receipt fields including `ballot_hash`, `nonce`, `previous_chain_hash`, `chain_hash`, and `receipt_sent_to` (the voter's own address, or `null` when the receipt email could not be queued).[^fn38][^fn39]

The vote page shows the receipt once, together with the ranking it has just sent. The ranking stays in that page's memory, from where the voter can copy it: it is not stored, put in an address or sent anywhere but in the vote itself, and leaving the page forgets it, the credential and the receipt. The browser error reporter also drops the `aria-label`, `title` and `alt` of the elements it describes, which on the ballot name the candidates being ranked.

Vote-receipt emails include the same receipt data plus a ballot verification URL.[^fn40]

Astra receipts are commitment-style proofs, not plaintext vote disclosures. The receipt email does not include ranking.[^fn86] The receipt hash commits to the full ranking together with election ID, credential ID, weight, and nonce. Therefore, a receipt alone does not prove ballot ranking to a third party. However, if a voter voluntarily discloses their ranking, credential ID, and nonce, a third party can recompute the hash and confirm consistency with the receipt. The system does not provide coercion resistance: receipts can be used by a voter to prove their own vote if they choose to disclose those inputs.[^fn87]

## 4A. Voting Credential Lifecycle

Voting credentials are not single-use tokens. Astra permits re-voting with the same credential; each new submission supersedes the prior final ballot for that credential, and only one final counted ballot remains per `(election, credential_public_id)` at any time.[^fn36][^fn88]

Credential IDs (`VotingCredential.public_id`) are URL-safe random strings (`secrets.token_urlsafe(32)`) scoped to a specific election.[^fn89][^fn90] On the web vote path, the authenticated user must own a credential row for the election and the submitted `credential_public_id` must pass a constant-time comparison against that row.[^fn82][^fn83]

A dedicated credential revocation state machine (e.g. `revoked`/`consumed` states) is not present in this implementation. Effective vote blocking occurs when a user loses their credential row, has a non-positive credential weight, or no longer holds an active vote-bearing membership.[^fn91]

Credential issuance is limited to election start transition (`draft -> open`). Out-of-band issuance paths are blocked with explicit operator-facing errors. Existing credentials keep their original `weight`; weight is not mutated after issuance.[^fn92][^fn93]

When an election leaves `open`, election credentials are anonymized by setting `VotingCredential.freeipa_username = NULL`. This enforces the invariant that credential rows carry no username linkage outside the open voting window while preserving chain-of-custody fields.[^fn94]

## 4B. Ballot Privacy Model

Before close-time anonymization, a ballot row can be linked to a voter identity at the database level through the join chain: `Ballot.credential_public_id → VotingCredential.public_id → VotingCredential.freeipa_username`.[^fn95][^fn96] This linkage is accessible to anyone with direct database access (e.g. a DBA) or application-level admin access to credential rows during the active voting window. The `Ballot` model is not registered in Django admin.

At close/tally time, Astra performs cleanup: election-linked credential and vote-receipt emails are scrubbed from the mail queue, and election credential usernames are anonymized (`VotingCredential.freeipa_username = NULL`).[^fn98][^fn99] The per-voter vote-submit throttle rows for the election are deleted as well. Ballot rows keep ranking, weight, receipt hash and chain hashes, but `Ballot.created_at` is truncated to its UTC date, so the exact submit time can no longer be matched against other records of when a voter was active. Ordering (the row `id`, which is chain order), hashing and verification never use it; the ballot-verify page only shows the date. The database trigger that keeps ballots append-only allows this one truncation, and only on a closed or tallied election. Two more places held the same exact times or the voter names, and are scrubbed in the same step: the private `ballot_submitted` audit rows (their `timestamp` is truncated to the UTC date, and managers see only a per-day ballot count, no hashes or times), and the recipient rows of the election's start and reminder mail runs (`MailRunRecipient.recipient` is emptied; a "remind pending voters only" run would otherwise list exactly who had not voted). Those rows are also created in username order rather than in credential order, and `close_election` first marks the election's unfinished start and reminder runs as finished (the runner re-checks, under the election row lock, that the election is still open before it renders any credential email), so no credential email is written after the scrub. Database backups taken before close still hold the full timestamps and the usernames; a data migration applied the same scrubs to elections that were already closed.

**Election emails in the post_office admin.** Credential and vote-receipt emails stay listed in the Django admin's Email list, read-only: their body, HTML preview, inline images and attachments are hidden, their addresses cannot be edited, and Resend and the Requeue action skip them (the admin refuses the change, and the stored body would otherwise be sent as stored to whatever address was added). Recipient, subject, status, dates and the sequential ids stay visible. Receipt emails are created in ballot order, so a member of the FreeIPA `admins` group who watches the list while voting is open can tell in which order voters voted, and therefore which chain position belongs to whom; after close, the ballot at that position is then linked to the voter. This is accepted rather than closed: the `admins` group is fully trusted with the database and the logs anyway (see the trust model below), and hiding the rows would remove the delivery status that operators use to investigate missing credentials. Keep the group small, and treat admin access during voting as sensitive.

The post-close model keeps ballots, audit data, and credential rows, but username linkage is removed for non-open elections (`freeipa_username = NULL`). This removes the credential table as a post-close identity linkage surface. It does not unlink ballots from credentials: `Ballot.credential_public_id` keeps the credential id, so a copy of a voter's credential email (or any mapping from usernames to credential ids recorded while voting was open) still identifies that voter's ballot rows after close. Election email templates therefore cannot load remote resources or put the voter's username, email or credential in a tag attribute, and they may only print those values: a voter-specific variable cannot be used in `{% for %}`, `{% with %}`, `{% firstof %}`, a comparison or any other tag, nor take any filter but `escape`. The only test allowed is a bare `{% if username %}` (also with `not`, `and`, `or`), because every voter has a username. So the email's markup is the same for every voter. The admin shows election emails without their bodies and hides the `ballot_submitted` audit rows.

Credential rows are created in random (CSPRNG-shuffled) order, so their `id` and `created_at` do not reveal the username order that the voter roll keeps. Elections issued credentials by code older than 2026-12-19 have credential rows in alphabetical username order: anyone with database access can sort the roll usernames and zip them with the credential rows, ordered by `id`, to link each voter to their ballots. Astra does not rewrite those rows, and database backups, dumps, WAL archives and replicas taken before 2026-12-19 keep that mapping until they age out.

**System trust boundary:** ballot secrecy during the open voting window depends on access controls to the application database and credential table. This is an operational control, not a cryptographic one. The system does not implement cryptographic ballot unlinkability at submission time.

## 5. Ballot Chain Integrity

Genesis chain hash is election-specific, preventing cross-election chain splicing from a shared genesis. `Election.chain_version` says which rule an election uses (`core.election_chain.election_genesis_hash` applies it):

- **Version 1** (every election started before the config manifest existed; also the model default, so elections created directly in tests or by `elections_reset` use it). The exact preimage string hashed (UTF-8) is `f"election:{election_id}. alex estuvo aquí, dejándose el alma."` and the genesis hash is `sha256(preimage_bytes).hexdigest()`.[^fn41] Past elections keep verifying under this rule: it is never removed.
- **Version 2** (`chain_root_kind = "config_anchor_v2"`; every election started by `open_election_for_start` since the manifest was added). The genesis hash is `sha256(f"election-v2:{election_id}:{config_manifest_sha256}")`, so the chain starts at a commitment to the count configuration.

Next chain hash (`core.election_chain.next_chain_hash`):[^fn42]

- **Version 1:** `sha256(f"{previous_chain_hash}:{ballot_hash}")`. `ballot_hash` can only be recomputed with the voter's secret nonce and credential id, so this chain does **not** cover the rankings and weights in the export: for a version 1 election, only a voter holding the receipt inputs can check what was stored for them.
- **Version 2:** `sha256(f"{previous_chain_hash}:{ballot_hash}:{content_digest}")` where `content_digest = sha256(json.dumps({"ranking": [candidate ids in order], "supersedes": <receipt this ballot replaces, or "">, "weight": weight}, sort_keys=True, separators=(",", ":")))`. Changing a stored ranking, weight or replaced receipt therefore breaks every chain hash after it, and `verify-ballot-chain.py` recomputes it from `ranking_candidate_ids`, `weight` and `supersedes` in `public-ballots.json` (and checks that `ranking` is the manifest's usernames for those ids). The verifier derives the counted set from the `supersedes` fields: a receipt is replaced at most once, by a later row, and each row's `superseded_by` and `is_counted` must be what that implies. Whether the replacing row is the same voter's cannot be seen in the export (credentials are not public); the insert trigger enforces it in the database. `supersedes` is exactly the inverse of the already public `superseded_by`, so it makes no ballot more linkable than it was.

#### Config manifest and chain version

At start the manifest is built (`elections_services.manifest.build_config_manifest`), stored on `Election.config_manifest` (frozen from then on) and written in full, with `config_manifest_sha256` (SHA-256 of its JSON with `sort_keys=True`, `separators=(",", ":")`), into the `election_started` payload, which is attested to Rekor. It holds: `version`, `election_id`, `number_of_seats`, `quorum`, `credential_count` and `eligible_weight_total` (how many credentials were issued and what they weigh in total; a verifier rejects a chain with more counted ballots or more counted weight), `tally_rule` (algorithm name and version, specification, `max_iterations`; the rule fixes omega and the tie window), `candidates` (`id`, `freeipa_username`, `tiebreak_uuid`) and `exclusion_groups` (`public_id`, `name`, `max_elected`, `candidate_ids`).

Deliberately not in it:

- The election `name`, `description` and `url`, and the candidates' `description` and `url`. They stay editable after the start (so voters can see corrections), and a binding commitment to values that may legitimately change would go stale. They never affect the count.
- `nominated_by`, dates and the eligibility group: they do not decide the count, and nominators are not otherwise published.

Only a database writer could change the stored manifest, and doing so changes its digest, so the genesis hash no longer matches the attested one. For a version 2 election the **tally, both exports, the ballot-acceptance check, and the election detail, candidate list, vote, audit-log and turnout-report pages read the stored manifest** (seats, quorum, candidates with their tie-break UUIDs, exclusion groups), not the live `Candidate`, `ExclusionGroup` and `Election.number_of_seats`/`quorum` rows: a database writer who edits those rows after the start changes nothing in the count or in the names and figures shown for it. Pages not listed here (the admin, the edit page, emails) still read the rows, and so do elections started before version 2. The tally also compares the stored manifest with the digest and genesis hash in the `election_started` entry, and with the digest Rekor holds for that entry when it was attested, and refuses to run on a mismatch (see "Tally"). A database trigger additionally freezes `number_of_seats`, `quorum`, `chain_version` and `config_manifest` once the election has started.

**Database-level guards, and what they are worth.** Beyond the model checks, version 2 elections have a `BEFORE INSERT` trigger on `core_ballot` (`core_ballot_check_insert`): the election must be `open`, `previous_chain_hash` must equal the current chain head (for the first ballot, the `genesis_chain_hash` of the election's `election_started` entry), and the credential must exist in the election with the same weight; and `(election, ballot_hash)` is unique. A re-vote still works: the new ballot is inserted extending the head, replacing a ballot of the same credential, and the old one is then marked superseded. Election status can only move forward in the model (a closed election cannot be set back to open, and `deleted` is terminal). **These are defence in depth, not a guarantee:** the production application's database user owns the tables, so it can drop a trigger or constraint. And because that same session can read every credential `public_id` and the current chain head, it can also insert a row that satisfies every check; the checks stop mistakes and malformed rows, not a writer who knows the rules. What an auditor can rely on is the attested chain and manifest, not these guards. (A forged record that the hourly Rekor sweep would then sign is addressed by the age limit, the attestation chain and the Rekor search in section 9; none of them prevents it.)

#### Public exports

Both `public-ballots.json` and `public-audit.json` start with the same root metadata so a verifier can reject a pair that mixes elections or snapshots: `election_id`, `chain_version`, `chain_root_kind`, `genesis_hash`, `chain_head` and `published_at` (UTC, when this copy was built; the stored ballots file is built once, at close). For version 2 the `election` object in `public-audit.json` also carries `config_manifest` and `config_manifest_sha256`, and the seats, quorum and exclusion groups in it, like the candidate usernames in each ballot's `ranking`, are read from the stored manifest rather than from live rows (older elections read the rows). The exports expose nothing that links a voter to a ballot, and the live chain head (which would show when a ballot was cast) is public only in the exports of a finished election; while voting is open only the daily checkpoints show it.

`public-ballots.json` includes per-ballot `ranking` (usernames), `ranking_candidate_ids`, `weight`, `ballot_hash`, `previous_chain_hash`, `chain_hash`, `is_counted` and `superseded_by`.[^fn43] At close, Astra also records `chain_head` in the public close event payload.[^fn44]

The two files are one logical publication: the stored ballots file lives at a stable URL and can be cached or mirrored separately from the audit export, so a verifier must run `verify-ballot-chain.py` with both files from the same download.

#### Verification scripts

Get the scripts from the repository (https://github.com/AlmaLinux/astra, `astra_app/core/static/`) at the commit the site runs, not from the site whose election you are auditing (a site being audited could serve altered scripts). The algorithm pages link each script there. Python 3.9 or later, standard library only.

The current scripts read the exports of elections of both chain versions. Elections 1 and 2 (chain version 1, algorithm 1.0) were first published in an older file format that `verify-ballot-chain.py` rejects ("Do not trust this export"); their stored `public-ballots.json` files were rebuilt once with `manage.py regenerate_election_artifacts 1 2` after the release that introduced version 2.0 (same ballots, with the election number and chain details added), and then verify against their attested start and close.

- `verify-ballot-hash.py`: recomputes the ballot hash from receipt inputs with the same payload and SHA-256 method as model code. It shows only that the receipt is internally consistent, not what the server stored.[^fn45]
- `verify-ballot-chain.py` (needs `public-ballots.json` and `public-audit.json`):[^fn46] reconstructs the chain from genesis, verifies per-row hash links and fails on fork, cycle, disconnected graph, missing genesis linkage or head mismatch; requires the genesis hash to be the one in the `election_started` payload (for version 2: derived from the manifest, whose digest must match the payload and the manifest in the audit file; a version 2 election cannot be presented as version 1); requires the head to equal the `election_closed` head and every `chain_head_checkpoint` head to lie on the chain, in order (attested checkpoints with an empty chain fail); rejects a pair of files from different elections, chain versions or snapshots, and duplicate receipts (`ballot_hash`); for version 2 recomputes each chain hash from the ranking ids and weight, checks the ranking names against the manifest, compares the election summary (seats, quorum, exclusion groups) with the manifest, and rejects more counted ballots or more counted weight than the manifest's `credential_count` and `eligible_weight_total`; and checks your own row (receipt found, previous ledger hash equal to your receipt's, not superseded, `ranking` and `weight` equal to the `my_ranking` / `my_weight` you enter). Leave the receipt as shipped for **auditor mode**: all of the above except your own row, with the skipped checks printed. Whatever was not checked is printed whatever the exit code. Exit codes: 0 all passed, 1 a check failed, 3 receipt not found, 4 nothing failed but something was not checked (no audit file, or no ranking entered). What it cannot show: that a counted ballot belongs to an eligible voter (credentials are not published), or anything about the rows of a version 1 election beyond its hash links.
- `verify-audit-log.py`: see "Rekor Transparency Log Attestation".[^fn103] Beyond the digest and signer checks it requires entries to be logged in event order (`integratedTime` never goes backwards), the Rekor entry's id, index and integrated time to be the exported ones, version 2 messages for version 2 elections, every checkpoint and `tally_completed` entry of a finished election to be attested, and entry URLs to be plain `https://<allowed host>/api/v1/log/entries/<id>` (no port, no dot segments).

- `verify-tally.py` (needs the same two files; a version 2.0 election only): recounts the counted ballots by the rule of section 7 with its own counter, which shares no code with Astra and was written from the rule and the record format alone, and compares every published `tally_round` field by field and `tally_completed` (`elected`, `eliminated`, `forced_excluded`, `quota`). It does not check chains or signatures, so run the other scripts as well. Set `blt_output` to also write a Droop BLT file.[^fn104]

The scripts' docstrings give the same instruction. Neither the repository nor the deploy pipeline publishes a checksum of the scripts: the commit the site runs is shown in the page footer.

## 6. Quorum Rules

Election model stores quorum as a percentage (`0..100`) in the `quorum` field with default `10`.[^fn47]

Quorum status calculation:

- Draft: eligible counts from current membership eligibility.
- Non-draft: eligible counts from issued voting credentials snapshot (`weight>0`).
- Participation from final ballots count and summed weight.[^fn48]

Required participation thresholds use integer ceil math for both voter count and vote weight:

- `required_voters = ceil(eligible_voters * quorum / 100)`
- `required_weight = ceil(eligible_weight * quorum / 100)`

and `quorum_met` is true only if both required thresholds are non-zero and both participation metrics meet/exceed thresholds.[^fn49]

After each ballot commit, Astra reevaluates quorum and records a `quorum_reached` event once conditions are met. A database constraint allows one such row per election. The event is hidden from the public export and from non-managers, and it is never attested to Rekor (the public log would reveal when quorum was reached); `election_closed` covers the outcome.[^fn50]

If quorum is not met, `close_election` and `tally_election` refuse (`require_quorum_or_confirmation`, "Quorum is not met: N of M required voters have voted") unless the caller passes `confirm_without_quorum`. The conclude and tally APIs take it as the JSON field `confirm_without_quorum` and the election page asks for it with a checkbox in the conclude and tally dialogs; the Django admin close and tally actions cannot give it, so a below-quorum election is concluded from the election page. A conclude that sends it applies to both the close and the tally. The automatic end never closes below quorum (it defers, see `docs/runbooks/election-lifecycle-automation.md`). `tally_election` also refuses an election with no counted ballots, with or without the confirmation: the seats would otherwise go to tie-break UUIDs and read as a result. Such an election can be closed but stays `closed`. Extension is a separate explicit action (`extend_election_end_datetime`) that validates a later/future end time and emits `election_end_extended`.[^fn51][^fn76][^fn84][^fn85]

## 7. The PRF Reference Meek Rule, with these deviations

### a) What Astra implements, and why

Astra implements the PR Foundation's Reference Meek Rule verbatim, in integer arithmetic (units of 10^-9 of a vote), with exactly three deviations (7g): exclusion-group caps, vacancies when the caps leave seats unfillable, and a recorded iteration safety net. Ties are settled by a lot (7f), which the rule leaves to the adopter and which is therefore not a deviation.[^fn52]

**A primer, for readers with no STV background.**

- *Single transferable vote (STV)* elects several winners from ranked ballots. A voter ranks candidates; the count moves votes along the rankings so that few votes are wasted.
- A *quota* is the number of votes that guarantees a seat. With `S` seats, any `S + 1` blocs of one quota each would need more votes than exist, so at most `S` candidates can reach it. Meek's method recomputes the quota at every step as the votes still held by candidates in the count, divided by `S + 1`: ballots that have run out of ranked candidates stop counting, so the quota falls as the count goes on.
- A candidate is *hopeful* while still in the count, *elected* once they reach the quota, and *eliminated* when removed for having the fewest votes (or *doomed*, when an exclusion group is full).
- Hand-count methods (the Gregory family, such as ERS97 or Scottish STV) move a whole surplus at once, by fixed fractions, and cannot revisit them. Meek's method instead gives every elected candidate a *retention factor* (Meek's and the PRF rule's *keep factor*, `kf`): the fraction of every vote that reaches them which they keep. The rest passes on to the voter's next choice. Because an elected candidate who keeps less lets more votes reach other candidates, which changes how much that candidate receives, the retention factors depend on each other and the count has to *iterate*: distribute all ballots, compare each elected candidate's votes with the quota, lower the retention factors of those above it, and repeat until the surplus is negligible. Only then is the lowest candidate eliminated, as if they had never stood (Meek's Principle 1).

**Why this rule.** The principle is: follow a well-accepted published method verbatim, deviate only where absolutely required, and document each deviation with its reason and source. Three published rule sets were candidates:

| Candidate | Verdict | Reason |
|---|---|---|
| PR Foundation Reference Meek Rule ("PRF rule"), verbatim | Adopted | Complete, unambiguous text; Hill/New Zealand 9-decimal arithmetic; an independent open-source counter (Droop `meek-prf`, by Jonathan Lundell) implements it line by line and ships reference counts. It leaves the tie procedure to the adopter. Lundell (PRF page comment, 2 January 2021) calls `meek-prf` "a straightforward and readable implementation of a 'good' set of parameters ... It's also a good choice to use if you're specifying a Meek method for a real-world election". |
| New Zealand Schedule 1A, verbatim | Rejected | The statute and Hill's program differ on clause 10 rounding and on the pseudo-random generator constants; the official calculator bulk-excludes zero-vote candidates although the text does not; the only open implementation (OpenSTV `MeekNZSTV`) says it "has not been verified". It would bring a vote-count-seeded PRNG, short-cut exclusion and the extraordinary-vacancy clauses. |
| Algorithm 123 (1987), verbatim | Rejected | Floating point "treated as exact": results are not guaranteed identical across machines, which is why its own first author replaced it. |

**What the choice buys.** An implementation of about 70 lines written from the rule text alone matched Droop `meek-prf` on winners, final votes and quota, to the last digit, on Droop's seven strict-ranking reference elections and on 5,068 random test elections. Integer arithmetic makes totals independent of ballot order. In about 8,500 of those random test elections no round needed more than 47 iterations; very uneven ballot weights can need far more (deviation 3).

**What it costs.** 9-decimal rounding sometimes settles a genuine tie silently (7f).

**The food election** (the Wikipedia example): 3 seats, 23 voters: 3 Orange>Pear, 8 Pear>Strawberry>Cake, 1 Strawberry>Orange>Pear, 3 Cake>Chocolate, 1 Chocolate>Cake>Hamburger, 4 Hamburger>Chicken, 3 Chicken>Chocolate>Hamburger.

| Counter | Quota rule | Winners |
|---|---|---|
| PRF rule / Droop `meek-prf` (version 2.0) | trunc9(sum v / 4) + 10^-9; first 5.750000001, final 4.957317081 | Pear, Strawberry, Hamburger |
| Version 1.0 | static floor(23/4)+1 = 6 | Pear, Cake, Hamburger (three-way tie at 3; first preferences eliminate Strawberry) |
| Gregory-family rules (Droop `wigm`, `scotland`, ...) | 5.75 / 6 | Pear, Cake, Hamburger |

| Stage | What happens | Key numbers |
|---|---|---|
| 1 | Pear elected in iteration 1 | quota 5.750000001; Pear 8.000000000 |
| 2 | 2 iterations; Chocolate eliminated (no tie) | Pear 5.750000008 (retention factor 0.718750001), Strawberry 3.249999992, surplus 0.000000007 < omega |
| 3 | 1 iteration; Orange and Chicken exactly tied at 3.000000000; window 3.000000007; Orange eliminated by the lot (lowest identifier) | surplus 0.000000007 |
| 4 | 7 iterations; Chicken eliminated (no tie) | quota falls 5.539062501 to 5.365853677; Strawberry 5.097560784 |
| 5 | Hamburger elected in iteration 1 | Hamburger 7.000000000 |
| 6 | 2 iterations; Strawberry elected in iteration 2 | quota 4.957317081; Strawberry 5.097560960; Pear 5.365853680; Hamburger 5.365853682; Cake 4.000000000 |
| C | seats full; Cake eliminated as the remaining candidate | |

Why Meek elects Strawberry: once Orange is eliminated, Orange's three ballots reach the already elected Pear, whose retention factor falls (0.72 to 0.49), so more of the eight Pear>Strawberry ballots flow on to Strawberry; the shrinking quota (5.75 to 4.96) then lets Strawberry clear it. Version 1.0 did not: its integer quota of 6 left Strawberry at exactly 3 alongside Orange and Chicken, and a first-preference tie-break eliminated Strawberry before the pass-through could help. The integer-quota tie is the first divergence, not the transfers. Reversing the Orange/Chicken lot changes no winner (Chicken out first; final quota 4.867424289).

### b) Lineage, with sources

In order, each with what it contributed and why Astra does not adopt it verbatim (full citations and URLs in the References list after 7k):

| Source | Role |
|---|---|
| Meek 1969 / 1970 (*Mathématiques et sciences humaines* 25 and 29; English in *Voting matters* 1, Papers I and II) | Principles, not a procedure: Principle 1 (an excluded candidate is treated "as if that candidate had never stood"), Principle 2 (an elected candidate "retains a fixed proportion of every vote received"); Paper II recalculates the quota as votes become non-transferable |
| Algorithm 123 (Hill, Wichmann, Woodall, 1987) | First complete rule set; adopted by the Royal Statistical Society. Not verbatim: floating point "treated as exact" |
| Hill 2006, *Voting matters* 22 | 9-decimal fixed point (floating point gives "no guarantee that exactly the same approximations will be used on different computer systems"), quota + 10^-9, election during iterations. Not verbatim: short-cut exclusion, 0.0001 threshold, first-difference and PRNG ties |
| New Zealand Schedule 1A (2004) | Codifies Hill's program. Not verbatim: see 7a |
| PRF Reference Meek Rule (c. 2010) | **Adopted** |
| Lundell and Hill 2007, *Voting matters* 24 | Why the quota is trunc9 + 10^-9: their conclusion ("...use an exact quota and require that candidates exceed the quota, or, alternatively, ... If exact computation is not practical, errors resulting from the deviation can be minimized by rounding up as little as possible -- for example, rounding up to the nominal precision of the specified rule"). Also why version 1.0's integer quota was wrong (Droop Proportionality Criterion; "defensible in the context of a hand-counting rule that deals with whole-vote transfers only") |
| Hill 1998, *Voting matters* 9 | G1, G3, vacancies |
| Otten 2001, *Voting matters* 13 | G2, "one by one", check "after every election and exclusion" |
| Wichmann 2000 / 2004, *Voting matters* 11 and 19 | Disjoint groups (Church of England practice); ties are a small-election problem; the 14% lot sensitivity |
| Lundell 2006, *Voting matters* 22 | Lot only |
| Kitchener 2005, *Voting matters* 20 (its second part, "Editorial notes on tie breaking") | Lot only (the editorial notes) |
| Bardal, Brill, McCune and Peters 2025; Brill and Peters 2023 | Context, not rule sources: Meek and Scottish STV on 1,070 real elections; rank-PJR+, which every STV variant can violate (in Astra's own random test elections, not in the papers, violations appeared only in tiny, sparse electorates) |
| Droop (Jonathan Lundell), commit `cf5829307f37c4c794786b66af45f09c15d68de3` | Reference counter (`meek-prf`) and the golden test fixtures |

### c) The rule

The rule text, quoted from the PRF page (https://prfound.org/resources/reference/reference-meek-rule/, page copyright 2010). Pinned copies: the Wayback snapshot of 2026-10-24 (http://web.archive.org/web/20261024090211/https://prfound.org/resources/reference/reference-meek-rule/) and the same text as comments in Droop's `meek_prf.py` at commit `cf5829307f37c4c794786b66af45f09c15d68de3` (https://github.com/jklundell/droop/blob/cf5829307f37c4c794786b66af45f09c15d68de3/droop/rules/meek_prf.py).

> **A. Initialize Election.** Set each candidate's state to hopeful or withdrawn. Set each hopeful candidate's keep factor kf to 1, and each withdrawn candidate's keep factor to 0. Set omega to 0.000001 (1/10^6).
>
> **B. Rounds.**
> **B.1 Test count complete.** Proceed to step C if all seats are filled, or if the number of elected plus hopeful candidates is less than or equal to the number of seats.
> **B.2 Iterate.**
> **B.2.a Distribute votes.** For each ballot: set ballot weight w to 1, and then for each candidate, in order of rank on that ballot: add w multiplied by the keep factor kf of the candidate (to 9 decimal places, rounded up) to that candidate's vote v, and reduce w by the same amount, until no further candidate remains on the ballot or until the ballot's weight w is 0.
> **B.2.b Update quota.** Set quota q to the sum of the vote v for all candidates (step B.2.a), divided by one more than the number of seats to be filled, truncated to 9 decimal places, plus 0.000000001 (1/10^9).
> **B.2.c Find winners.** Elect each hopeful candidate with a vote v greater than or equal to the quota (v >= q).
> **B.2.d** Calculate the total surplus s, as the sum of the individual surpluses (v - q) of the elected candidates, but not less than 0.
> **B.2.e Test for iteration finished.** If step B.2.c elected a candidate, continue at B.1. Otherwise, if the total surplus s is less than omega, or (except for the first iteration) if the total surplus s is greater than or equal to the surplus s in the previous iteration, continue at B.3.
> **B.2.f Update keep factors.** Set the keep factor kf of each elected candidate to the candidate's current keep factor kf, multiplied by the current quota q (to 9 decimal places, rounded up), and then divided by the candidate's current vote v (to 9 decimal places, rounded up). Continue iteration at step B.2.a.
> **B.3 Defeat low candidate.** Defeat the hopeful candidate c with the lowest vote v, breaking any tie per procedure T, where each candidate c' is tied with c if vote v' for c' is less than or equal to v plus total surplus s. Set the keep factor kf of c to 0.
> **B.4 Continue.** Proceed to the next round at step B.1.
>
> **C. Count Complete.**
> **C.1 Elect remaining.** If any seats are unfilled, elect remaining hopeful candidates.
> **C.2 Defeat remaining.** Otherwise defeat remaining hopeful candidates.
>
> **T. Breaking ties.** Ties can arise in B.3, when selecting a candidate for defeat. Use the defined tiebreaking procedure to select for defeat one candidate from the group of tied candidates.
>
> **Notes. Elect or defeat:** "Elect or defeat candidate" mean "set candidate's state to elected or defeated, respectively".

The quotation ends there. The rule's keep factor `kf` is what this runbook, the audit log page and the published `retention_factors` field call the retention factor, and where the rule *defeats* a candidate, this runbook and the audit log page say the candidate is *eliminated* (the published fields keep both words: `eliminated`, but `defeated_remaining` and the `defeat` flags of 7f). The PRF page's notes go on to describe an optional sub-step, "Multiple simultaneous defeats", that eliminates "sure losers" together; it is left out of the quotation because Astra does not adopt it, and Droop `meek-prf` does not use it either (7g).

**The rule in integer arithmetic** (exactly what Droop `meek-prf` computes). All quantities are Python `int` in units of 10^-9 of a vote: `SCALE = 10**9` (one vote), `OMEGA = 10**3` (0.000001). `ceil_div(a, b) = -(-a // b)`. `S` is the total number of seats. `m` is a ballot's integer weight.

| Step | Integer form | Rounding |
|---|---|---|
| B.2.a share | `keep = ceil_div(w * kf[c], SCALE)`; `v[c] += keep * m`; `w -= keep`; stop the ballot when `w <= 0` or the ranking ends | product rounded up to 9 dp, then multiplied by the weight |
| skip | a candidate with `kf == 0` (eliminated, doomed) is skipped and the ballot continues | |
| B.2.b quota | `T = sum(v[c] for c in hopeful + elected)`; `q = T // (S + 1) + 1` | truncated, plus one unit |
| B.2.c elect | hopeful `c` with `v[c] >= q` | exact comparison |
| B.2.d surplus | `s = max(sum(v[c] - q for c in elected), 0)` (includes candidates elected in this iteration) | exact |
| B.2.e stop | elected in this iteration: back to B.1; else `s < OMEGA`: "omega"; else (not the first iteration of the round) `s >= last_s`: "stable"; else continue | exact |
| B.2.f retention factors | `kf[c] = ceil_div(ceil_div(kf[c] * q, SCALE) * SCALE, v[c])` for every elected `c` | two round-ups: `kf*q` to 9 dp, then `/v` to 9 dp |
| B.3 window | `low = min(v[c] for c in pool)`; tied = `{c in pool : v[c] <= low + s}` | exact |

Details that matter for digit-exact agreement with Droop:

- A weight-`m` ballot counts exactly as `m` identical weight-1 ballots (the share is computed for weight 1 and rounded, then multiplied by `m`). Splitting a weight-m ballot into m weight-1 ballots, or merging identical rankings, gives identical records, so aggregating identical rankings before counting is legal.
- `kf` is not clamped at 1 (the PRF text and Droop do not; Algorithm 123 does). If `kf > 1` ever arises, `w` goes negative and the ballot stops.
- The "first iteration" exception is per round: the previous surplus resets at the start of every round.
- After an iteration that elected, retention factors are not updated (B.2.e jumps to B.1 before B.2.f), so the next round's first iteration often repeats the previous distribution.
- Elimination uses the round's last distribution (its votes and its surplus); there is no fresh distribution before elimination.
- The PRF rule elects every hopeful at or above the quota in one step, Droop in candidate order. Astra elects them one at a time, highest vote first, then highest identifier (G2). Without caps this changes only the order of the `elected` lists, never the set or any number.
- An elected candidate with `v = 0` in B.2.f would divide by zero, in Droop too. `tally_meek` raises `ValueError`; it did not occur in any test election.

**A fully worked small count** (Lundell and Hill's first example, Droop's election 42): 2 seats; 4 ballots A>B, 2 ballots C. Stage 1, iteration 1: A 4.000000000, B 0, C 2.000000000; total 6, quota = 6/3 + 10^-9 = 2.000000001. A is at least the quota and is elected; the surplus is 4.000000000 - 2.000000001 = 1.999999999. Stage 2 (the round starts again with A's retention factor still 1), iteration 1 repeats the same distribution and surplus 1.999999999 is above omega, so the retention factors are updated: A's `kf = ceil(ceil(1.000000000 * 2.000000001) / 4.000000000)` = 0.500000001. Iteration 2: A keeps 0.500000001 of each of 4 ballots, so A 2.000000004; B receives the rest, 1.999999996; C 2.000000000. The total is still 6.000000000, the surplus is 2.000000004 - 2.000000001 = 0.000000003, below omega: the round ends. B has the lowest vote, 1.999999996; C's 2.000000000 is outside the window (1.999999996 + 0.000000003 = 1.999999999), so there is no tie and B is eliminated. One seat is open and C is the only hopeful, so step C elects C. Winners A and C. In exact arithmetic B and C would tie at 2; this is the rounding caveat of 7f.

### d) Ballots

A ballot is a strict ranking of distinct candidate ids from the manifest, with an integer weight 0-1,000,000. No equal preferences (Algorithm 123 and the PRF rule omit them; Hill: "the complications may be too many to be worth it"). Submission already refuses empty rankings, duplicates and candidates off the slate, so the tally meets an invalid ballot only if a stored row is corrupt. For that case `tally_meek` and `verify-tally.py` read a ranking up to, not including, its first invalid entry (a value that is not an int id of a manifest candidate, or a repeat of an earlier entry) and ignore everything after it (New Zealand clause 37 ignores a non-unique preference and everything after it). A ranking that is not a list counts as empty. Each such ballot is flagged in the result as `truncated_ballots` (0-based indices into the counted ballots in id order, which is `public-ballots.json`'s order filtered by `is_counted`). Weight 0 ballots are valid and contribute nothing. A weight-m ballot counts as m identical ballots. A tally with no ballots at all is refused (`tally_election` raises); that is election policy, outside the counting rule.[^fn54]

### e) Exclusion groups (deviation 1)

An exclusion group limits how many of its candidates may be elected (`max_elected`, at least 1 and at most the seats). **Each candidate may be in at most one group**; an intersection of two groups is modelled as a group of its own. Overlapping groups are refused at draft save, at start and in `tally_meek`; a cap of 0 is refused in `tally_meek`. The rules, with `room(g)` = the cap minus the elected members of `g`, and `fillable(H)` = `min(open seats, hopefuls without a group + sum over groups of min(room(g), hopefuls of g))` for a set of hopefuls `H`, where open seats = seats minus elected (with disjoint groups this closed form is exact: it equals the largest number of `H` that can still be elected together; it is the shared function `fillable_seats`, also used by the start preview):

- **G1 Doom.** When an election brings a group to its cap (room 0), every hopeful in that group is eliminated at once ("doomed") and its retention factor set to 0, recorded in `forced_exclusions` with `triggered_by`. (Hill 1998: the traditional single-constraint rule, which Hill judges "right"; "doomed" is Otten's term.)
- **G2 Order.** In B.2.c candidates are elected one at a time, highest vote first; among exactly equal votes, highest `tiebreak_uuid` first (T3, 7f). G1 applies after each election, and a candidate it dooms is not elected. (Otten 2001: "the election of one could cause the other to be doomed"; candidates must be elected and excluded "one by one".)
- **G3 Guard.** In B.3 a hopeful `c` is *guarded* when `fillable(H - {c}) < fillable(H)`. The lowest unguarded hopeful is eliminated and the tie window applies among the unguarded only. (Hill 1998's "guarded": "not to be excluded, but still to receive votes until reaching a quota".) When the count is not complete at least one hopeful is unguarded (with disjoint groups: if `|H| > fillable(H)`, either open seats are fewer than the sum, so no single removal lowers it, or some group has more hopefuls than room, whose members are unguarded). Guarded hopefuls whose vote was within the window are listed as `elimination_protected`.
- **G4 Completion.** B.1 reads: proceed to step C if all seats are filled, or if the number of hopefuls is at most the number of seats that can still be filled (`len(elected) >= S or len(H) <= fillable(H)`). Step C then elects every remaining hopeful (they always fit together, so no order and no tie-break is involved). Seats the caps make unfillable stay vacant.

Without groups G1-G4 reduce to the PRF rule exactly. **Why disjoint only:** with overlaps the closed form is wrong and doom and guard fail. Two constructed cases: (a) candidates 1, 2, 3; G1 = {1, 2} cap 1; G2 = {1, 3} cap 1; 2 seats; ballots 5x[1], 3x[2], 3x[3]: candidate 1 reaches the quota first, which fills both groups and dooms 2 and 3, so a seat stays vacant although {2, 3} is a full conforming committee; (b) G0 = {1, 2, 3, 5} cap 1, G1 = {1, 4} cap 1, 2 seats: electing 1 first fills both groups and leaves a seat vacant although {2, 4} was feasible. The Church of England program "requires that every candidate is a member of one and only one constraint group" (Wichmann 2000).

**Vacancies (deviation 2).** When the caps leave fewer electable candidates than seats, the count ends by G4 and the unfillable seats stay vacant. Caps take precedence over filling the committee (Hill 1998: "it may even be that no solution is possible. Regulations need to deal with such cases"; New Zealand clause 21 accepts vacancies). The start dialog warns, without blocking, when the caps already make a full committee impossible, and says how many seats can be filled.

**Why completion is tested against the seats that can still be filled (G4).** 4 seats; candidates A=1, B=2, X1=3, X2=4; group {X1, X2} with cap 1; ballots 10 A>B>X2, 1 B, 3 X1, 2 X2. The PRF text's B.1 compares candidates with seats: four candidates for four seats would end this count before any transfer, and step C would have to seat both X1 and X2, which the cap forbids. Under G4 only three seats can be filled (the group can take one), four hopefuls exceed that, and the count runs: A and B are elected, their surplus reaches X2, X2 reaches the quota, X1 is doomed and one seat stays vacant. A fifth candidate whom no ballot ranks does not change the X1/X2 contest: X2 still wins it, and step C seats the fifth candidate.[^fn57]

### f) Ties

Procedure T is Astra's lot; the PRF rule says only "use the defined tiebreaking procedure", and Droop's is a fixed order.[^fn58]

- **T1 Who is tied.** For an elimination: every candidate in the pool (all hopefuls; under caps, the unguarded hopefuls) with `v' <= v + s`, where `v` is the lowest vote in the pool and `s` the total surplus of the round's last iteration (PRF B.3).
- **T2 The lot.** Each candidate has a random `tiebreak_uuid`, drawn when the election starts and attested in the `election_started` manifest before any ballot exists. The tied candidate with the lowest `tiebreak_uuid` is eliminated. UUIDs are compared as the exact strings in the manifest (`str(uuid.UUID)`: lowercase, hyphenated, fixed width), whose string order equals their 128-bit numeric order. `tally_meek` rejects duplicate values (the database also enforces `uniq_candidate_election_tiebreak_uuid`).
- **T3 Election order.** Needed only under caps (G2): highest vote first; among exactly equal votes, the highest `tiebreak_uuid` first. Recorded as an `election_order` tie only when the order decides who is elected (a set of exactly-equal-vote winners of one iteration of which not all end up elected).

Tie records are published in each `tally_round` as `tie_breaks`: for an elimination `{"type": "elimination", "candidate_ids", "votes", "lowest_vote", "surplus", "window", "lot", "selected"}`, for an election order `{"type": "election_order", "candidate_ids", "votes", "lot", "ordered", "reason"}` (`"exclusion_group"` or `"seats"`). Every tie is thus checkable from the published files.

**The lot is drawn at start.** In `open_election_for_start`, after every validation has passed and credentials are issued, and before the manifest is built, every candidate's `tiebreak_uuid` is replaced by a fresh `uuid.uuid4()` (os.urandom-backed). Nothing done in draft can steer the lot (an identifier fixed when the candidate was added could be steered by deleting and recreating the candidate until it sorted where wanted, with no record of it), a refused start leaves the lot untouched, and a repeated start leaves a public Rekor entry. Algorithm 123 asks of its generator that "nobody can manipulate it to favour a particular candidate". No published source addresses operator-chosen tie orders; this safeguard is the project's own. The start is signed as the last step of its transaction, so a refused or failed start signs nothing; only a failure of the commit itself can leave a signed start entry for an election that then did not open. Such an orphan entry commits to a lot that was never published: when asked about it, point out that the election's audit log holds exactly one `election_started` entry, which is the later one, and that the orphan's `transitioned_at` precedes it.

**Why a lot only.** Algorithm 123 chose a pseudo-random choice because first/last-difference rules "add much complication for no real advantage"; Lundell: "We should prefer random tie-breaking in all cases" and prior-round rules rest on preferences for excluded candidates, which "violates Meek's Principle 1"; the "Editorial notes on tie breaking" that form the second part of Kitchener's paper in *Voting matters* 20: "just drawing lots would be adequate" and first-difference rules give "preference to first-preference votes as opposed to transfers -- this seems against the spirit of STV"; the PRF reference counter uses a fixed order. Hill, whose program uses ahead-at-first-difference (AAFD), adopted it "somewhat against my will" and concedes it is "contrary to Meek's stated principles". The alternative, New Zealand clauses 19 and 40 (AAFD over the count's iterations, then the lot), is statutory and closer to some voters' intuition ("more first preferences wins"), but contrary to Principle 1 and needs a transposed definition of "step". The cost of a lot: it decides every tie, and a different draw can change who is elected (Wichmann reports "14% of cases which question the validity of the random choice", *Voting matters* 19).

**The rounding-settled ties caveat.** 9-decimal rounding sometimes settles a genuine tie silently. In Lundell and Hill's first example (7c), B and C tie at 2 in exact arithmetic; under the rule A keeps 2.000000004, B receives 1.999999996 and is eliminated against C's 2.000000000 with no tie reported. Droop's own test election 513 ("Pollux and Helen should tie") behaves the same way (Pollux 2.999999995 against Helen 3.000000000). The rule's window catches some such cases (Lundell and Hill's second example, where E 3.333333328 and F 3.333333317 are tied by the window) but not all. In Droop's M135, which neither Algorithm 123 nor Hill's program reported as a tie (the postscript in *Voting matters* 22 compares the two programs), the window does report a tie (C13 and C16); this runbook does not claim it is the same tie. The silent case is accepted because it is rare (1 in 1,493 random elections with 5-30 voters, 0 in 3,575 with 8-400 voters, against Droop's quasi-exact `meek` with the same lot), because the outcome is one the lot could also have produced (Wichmann: "where there is really a tie, either result is acceptable"), and because Hill's program, the New Zealand statute and the PRF rule all do it. Astra discloses it without changing the rule: `narrow_decisions` flags every election with `v - q` below omega and every elimination whose next candidate outside the window is within omega, and the audit-log page shows 2.0 numbers in full nine decimals. The flag is non-normative; the rule does not use it. Wichmann's remedy (for each lot decision, recount with the other choice and publish whether the elected set changes) is not implemented.

### g) Deviations from the PRF rule

| Deviation | Why required | Source |
|---|---|---|
| 1. Exclusion-group caps G1-G4, disjoint groups only (7e) | The PRF rule has no constraints; Astra elections limit candidates per employer or similar | Hill 1998 (doom, guard, vacancies); Otten 2001 (one by one); Wichmann 2000 (disjoint groups) |
| 2. Vacancies when the caps leave seats unfillable (7e) | Caps take precedence over filling the committee | Hill 1998; New Zealand clause 21 |
| 3. Iteration safety net: `max_iterations = 1000` per round. If iteration 1000 of a round would continue (B.2.e says neither "elected", "omega" nor "stable"), the round ends as if the surplus had stopped falling (go to B.3 with that iteration's votes and surplus) and the record says so (`status: "iteration_limit"`, `iteration_limit_reached: true`) | A tally that raises can never be retried to a different result; the rule's own stop bounds the loop only in theory. Elections with equal or near-equal ballot weights converge quickly (no stage needed more than 47 iterations in about 8,500 random test elections), but small uneven weights have taken a few hundred iterations in one stage, and the limit is reachable with very uneven weights (1 to 1,000,000 in 14 ballots stopped at 1000 with 0.088 of a vote still to move). When it fires, the elimination uses the tie window of that unsettled surplus, so the lot can decide between candidates that are far apart; the record then carries a `defeat_at_iteration_limit` entry in `narrow_decisions` (the eliminated candidate and the surplus) | Algorithm 123's `MaxIterations = 500`, after which it prints "Failure to converge" and continues |

`max_iterations` is a `tally_meek` parameter (1 to 1000) and is attested in the manifest's `tally_rule`. **Not deviations:** procedure T (the rule leaves it to the adopter, 7f) and ballot weights (multiplicities, counted exactly as the reference counter counts repeated ballot lines).

**Deliberately not adopted, and why.**

- The optional batch elimination of "sure losers": not in `meek-prf`, and single eliminations keep the count readable.
- New Zealand's ahead-at-first-difference and its PRNG (7f).
- New Zealand's short-cut exclusion and 0.0001 threshold: the PRF omega of 10^-6 and the stable-surplus test supersede them.
- New Zealand clauses 20-21, withdrawal of unranked candidates leaving an extraordinary vacancy: Astra seats a candidate nobody ranks by step C when a seat would otherwise stay empty (Algorithm 123 also elects all remaining candidates).
- Exact or quasi-exact arithmetic (Droop's parametric `meek` rule offers guarded and rational arithmetic): it would report the rare rounding-settled tie, but it is not a published reference rule, Droop's author recommends `meek-prf` for real elections (7a), and it would leave the published text.
- Algorithm 123's floating point and its election only at the end of an iteration.
- Equal preferences.

### h) Published data and how to recount

Every number in a 2.0 record is a 9-decimal string (`"5.750000001"`), the exact integer value divided by 10^9, so the records are an exact certificate of each step. There is one `tally_round` audit entry per iteration (one per B.2 iteration), with these keys:

| Key | Meaning |
|---|---|
| `iteration` | 1-based sequence number over the whole count |
| `stage` | PRF round number (B.1 loop count; Droop's "Round n"); `0` only for the informational record |
| `stage_iteration` | iteration within the stage, 1-based |
| `quota`, `votes_total` | q and T of this iteration (B.2.b) |
| `non_transferable` | total ballot weight minus T: exhausted weight plus rounding residue (Droop's "Residual", which leaves out ballots that rank nobody) |
| `retention_factors` | retention factors used by this iteration's distribution, for all candidates (`"0.000000000"` for eliminated or doomed) |
| `retained_totals` | votes v from this iteration's distribution, for all candidates |
| `total_surplus` | s (B.2.d) |
| `status` | `"iterate"`, `"elected"`, `"omega"`, `"stable"`, `"iteration_limit"`, or `"complete"` (informational record) |
| `quota_reached` | hopefuls with v >= q in B.2.c, in G2 order (includes any doomed before being elected) |
| `elected` | everyone elected in this record, in order: the B.2.c winners, then any step C.1 winners |
| `winners_over_seats` | quota reachers not elected because the seats were full (expected always empty) |
| `forced_exclusions` | G1 dooms (`candidate_id`, `group_public_id`, `group_name`, `triggered_by`, `reason`) |
| `eliminated`, `elimination_protected` | the B.3 elimination after this iteration; guarded hopefuls (G3) within the tie window |
| `tie_breaks`, `narrow_decisions` | T records (7f) and the non-normative flags (7f): `election` (elected within omega of the quota), `defeat` (next candidate within omega of the eliminated one), `defeat_at_iteration_limit` (elimination taken when the iteration limit ended the round; carries the unsettled `surplus`) |
| `elected_to_fill_remaining_seats`, `defeated_remaining` | step C.1 and C.2 |
| `iteration_limit_reached` | deviation 3 fired |
| `seats`, `elected_total`, `eligible_candidates`, `count_complete` | running state after the record's events |
| `audit_text`, `summary_text` | non-normative prose |

The elimination (B.3) and step C are written into the record of the iteration whose votes they used. If B.1 holds before any iteration (too few candidates, or the caps already fit), one informational record is published (`stage: 0`, `status: "complete"`, votes from one distribution with every retention factor 1). The result `tally_result` holds `quota` (the final quota), `elected` (in election order), `eliminated` (B.3 eliminations in order), `forced_excluded` (G1 dooms in order), `truncated_ballots` (7d), `rounds` and `algorithm` (`name`, `version`, `specification`, `max_iterations`).[^fn67]

**`verify-tally.py`** (section 9) recounts from `public-ballots.json` and `public-audit.json` with its own counter, written from the rule text and this section alone, and compares each published record field by field, `tally_completed` included. Set `blt_output` in it to also write the counted ballots as a Droop BLT file.

**Recounting with Droop** (an independent program; Droop is not on PyPI and has no exclusion groups):

```bash
git clone https://github.com/jklundell/droop.git && cd droop && git checkout cf5829307f37c4c794786b66af45f09c15d68de3
python3 Droop.py meek-prf dump /path/to/election.blt   # report, then the tab-separated dump
```

(Run from the clone so `import droop` resolves; Droop's README says it was tested with Python 3.7, and it ran under 3.14.) Compare the winners, each round's quota and votes, and the final quota with the published records. Droop's count equals Astra's only when no record has `forced_exclusions` or `elimination_protected`, i.e. no cap ever bound; Droop elects simultaneous winners in candidate order (compare elected candidates as sets); it refuses a profile whose total weight is below the number of candidates and one with more seats than candidates. In the `.blt` file the `[tie ...]` line lists every candidate's BLT index, lowest `tiebreak_uuid` first, because Droop eliminates the first listed.

### i) Edge cases

- Fewer candidates than seats: step C elects them all at once, with one informational record.
- A candidate nobody ranks is seated by step C when a seat would otherwise stay empty (the alternative, New Zealand clauses 20-21, withdraws them and leaves a vacancy).
- Vacancies: see 7e.
- There is no withdrawal after the start; if it is ever added, use the rule's `withdrawn` state (retention factor 0).
- The seat guard: if more candidates reach the quota than seats remain, the extra ones are listed in `winners_over_seats` (unreachable in theory).
- An elected candidate with `v = 0` makes `tally_meek` raise `ValueError` (not observed).
- Guardrails enforce bounds (seats, ballots, candidates, `max_iterations`, candidate IDs, `tiebreak_uuid` presence and uniqueness, cap at least 1, no overlap), and an empty candidate list raises `ValueError("must have at least one candidate")`.[^fn61][^fn62]

### j) Freezing 2.0

Version 2.0 is defined by this section and pinned by the golden tests in `astra_app/core/tests/test_elections_meek_prf.py`, which compare every round Droop `meek-prf` reports at commit `cf5829307f37c4c794786b66af45f09c15d68de3` (Droop's dump has no intermediate iterations) and this section's worked examples. A change that alters the output of any of those tests is a new algorithm version with its own page and tests. `max_iterations` (1000) is attested in each manifest's `tally_rule`. A version 2 election counts with the values in its attested manifest, and the tally refuses to run if the manifest's algorithm name or version is not the one the code implements. The `specification` named in a manifest's `tally_rule` is this file at the commit of the release that started the election.[^fn60]

### k) Algorithm versions

`tally_result["algorithm"]["version"]` says which rules produced a stored tally, and a stored tally is never recomputed when the code changes. Astra does not keep the old rules selectable: to recount a tally, use the rules of the version it carries (the version 1.0 code is at commit `63435b9c`: https://github.com/AlmaLinux/astra/blob/63435b9c/astra_app/core/elections_meek.py). Every election tallied before version `2.0` was released carries `1.0`. Each version has its own page for voters and auditors: `/elections/algorithm/1.0/` and `/elections/algorithm/2.0/` (`/elections/algorithm/` redirects to the current one; the two production tallies still carry that bare URL in their attested payload).

The `audit_text` and `summary_text` stored with each `tally_round` are explanations, not rules. They are not attested and may be worded differently by a later release of the same version; only the numbers and the `tie_breaks` traces are the record. The explanations of a stored tally are never rewritten, so a 1.0 tally keeps its own wording ("quota" reached rather than exceeded, "tied" meaning exactly equal).

| Version | Rules |
|---|---|
| `1.0` | Static integer Droop quota, `floor(total_weight / (seats + 1)) + 1`, over all ballots including those that later exhaust. A hopeful candidate was elected at `retained >= quota - epsilon`; when more reached it in one step than there were seats left, those with the highest totals were elected. Stages ended when the largest retention-factor change was below `epsilon = 1e-28`; after `max_iterations = 200` iterations without that the tally raised and the election stayed `closed`. The exact-fit rule elected all remaining candidates only when they were exactly as many as the open seats, without checking exclusion groups; with fewer, the count went on and eliminated candidates that never reached the quota (leaving seats empty). Elimination ignored group caps, so a cap could be exceeded. Ties were exact equality of the stored totals, so mathematically equal totals that differed in the last digits were decided without any tie-break; when one of the first three tie-break rules isolated one candidate, the rest of the tied set followed in candidate-id order. The ballots were summed in no fixed order, so a recount can differ from the published figures in the last digits. Recount inputs for a 1.0 election: the counted ballots and candidate names from `public-ballots.json`, the candidates with ids and tie-break UUIDs from the `election_started` entry, and seats and exclusion groups from the `election` object of `public-audit.json`; whether a recount with the 1.0 code reproduces a published result has not been checked end to end. |
| `2.0` | The PR Foundation Reference Meek Rule with exclusion groups (section 7). |

Version `1.0`'s standing: its static `floor(T/(S+1))+1` quota is, in Lundell and Hill's words, defensible only for hand counts with whole-vote transfers; it violates Woodall's Droop Proportionality Criterion; in the food election (7a) it created the tie that decided a seat. Its results stand under the 1.0 label and are never recomputed.

### References

- B. L. Meek, "Une nouvelle approche du scrutin transférable", *Mathématiques et sciences humaines* 25 (1969) pp 13-23, https://www.numdam.org/item/MSH_1969__25__13_0 ; "(fin)", 29 (1970) pp 33-39, https://www.numdam.org/item/MSH_1970__29__33_0 ; in English: *Voting matters* 1 (1994), Paper I https://www.votingmatters.org.uk/ISSUE1/P1.HTM and Paper II https://www.votingmatters.org.uk/ISSUE1/P2.HTM
- I. D. Hill, B. A. Wichmann, D. R. Woodall, "Algorithm 123: Single transferable vote by Meek's method", *The Computer Journal* 30(3), 1987, pp 277-281, doi:10.1093/comjnl/30.3.277; re-typeset copy https://svn-us.apache.org/repos/asf/steve/trunk/stv_background/meekm.pdf
- I. D. Hill, "Implementing STV by Meek's method", *Voting matters* 22 (2006) pp 7-10, https://www.votingmatters.org.uk/ISSUE22/I22P2.pdf
- Local Electoral Regulations 2001 (SR 2001/145), Schedule 1A, version as at 1 July 2025: http://web.archive.org/web/20250723141835/https://www.legislation.govt.nz/regulation/public/2001/0145/latest/096be8ed81f6bc3c.pdf
- Proportional Representation Foundation, "Reference Rule: Meek's Method", https://prfound.org/resources/reference/reference-meek-rule/ (pinned copy: http://web.archive.org/web/20261024090211/https://prfound.org/resources/reference/reference-meek-rule/)
- J. Lundell, I. D. Hill, "Notes on the Droop quota", *Voting matters* 24 (2007) pp 3-6, https://www.votingmatters.org.uk/ISSUE24/I24P2.pdf
- I. D. Hill, "STV with constraints", *Voting matters* 9 (1998) pp 2-4, https://www.votingmatters.org.uk/ISSUE9/P1.HTM
- J. Otten, "STV with multiple constraints", *Voting matters* 13 (2001) pp 4-7, https://www.votingmatters.org.uk/ISSUE13/P3.HTM
- B. A. Wichmann, "Checking two STV programs", *Voting matters* 11 (2000), https://www.votingmatters.org.uk/ISSUE11/P4.HTM ; "Tie Breaking in STV", *Voting matters* 19 (2004), https://www.votingmatters.org.uk/ISSUE19/I19P1.PDF
- J. Lundell, "Random tie-breaking in STV", *Voting matters* 22 (2006) pp 1-6, https://www.votingmatters.org.uk/ISSUE22/I22P1.pdf
- Earl Kitchener, "A new way to break STV ties in a special case", *Voting matters* 20 (2005) pp 9-11, https://www.votingmatters.org.uk/ISSUE20/I20P3.PDF ; its second part, "Editorial notes on tie breaking", is the source of the two quotations in 7f
- Tuva Bardal, Markus Brill, David McCune and Jannik Peters, "Proportional Representation in Practice", AAAI 2025, https://ojs.aaai.org/index.php/AAAI/article/view/33483 ; arXiv:2505.00520
- Markus Brill and Jannik Peters, "Robust and Verifiable Proportionality Axioms for Multiwinner Voting", EC 2023, arXiv:2302.01989
- Droop, https://github.com/jklundell/droop , commit `cf5829307f37c4c794786b66af45f09c15d68de3` (reference counter `meek-prf` and the golden test fixtures; GPLv3, as is Astra)

## 8. Audit Report

Audit records are stored in `AuditLogEntry` with `event_type`, JSON `payload`, timestamp, and `is_public` visibility flag.[^fn65]

Observed election event emission in code includes:

- Public: `election_started`, `election_end_extended`, `chain_head_checkpoint`, `election_closed`, `tally_round`, `tally_completed`, plus `rekor_attestation_disabled` and `rekor_attestation_failed` (empty payloads).
- Private (managers only): `quorum_reached`, `ballot_submitted`, `election_credentials_delivered`, `election_anonymized`, `election_close_failed`, `tally_failed`, `election_auto_start_failed`, `election_auto_end_deferred_quorum` and `election_hidden`.[^fn7][^fn38][^fn50][^fn66][^fn77][^fn78][^fn79][^fn80][^fn81][^fn85]

`tally_round` payload (one entry per iteration, `round` = its position, then the record of 7h) includes machine-verifiable round artifacts: quota, retention factors, votes, total surplus, non-transferable weight, status, tie records, exclusions, narrow-decision flags, and generated audit/summary text. Version 1.0 tallies keep their own record shape.[^fn67]

Public audit export contains only `is_public=True` events, strips `actor` from payload, and exports timestamps as dates (`YYYY-MM-DD`).[^fn68]

The web audit-log page is available only after close/tally; non-managers see only public entries, while managers can also view grouped ballot-submission summaries.[^fn69]

## 9. Public Verification

Published verification surfaces:

- `GET /elections/<id>/public/ballots.json`
- `GET /elections/<id>/public/audit.json`
- `GET /elections/ballot/verify/#receipt=<hash>` (the page looks the receipt up with a POST; it is never sent in a URL the server sees)
- `GET /elections/<id>/audit/`[^fn70]

Ballot verify accepts 64-char hex receipts (case-insensitive; normalized to lowercase before matching) and is rate-limited. It reports whether the receipt hash exists, whether it is superseded/final, and the page links to the public ballots JSON (closed/tallied elections) plus the web audit-log page.[^fn71] The page answers in a coloured box (counted, replaced by a later ballot, or no ballot with that code) and keeps the details and the verification scripts closed below it. Until the election is tallied, the box says only that the ballot is recorded.

Voters can independently verify:

1. Receipt hash recomputation with `verify-ballot-hash.py`.
2. Inclusion and chain consistency with `verify-ballot-chain.py` against published ballots + chain head.[^fn72]
3. Rekor attestation verification with `verify-audit-log.py` against `public-audit.json`: digests, the signer key and the log entries (see "The signer key").[^fn103]
4. The count, for a version 2.0 election: `verify-tally.py` (needs `public-ballots.json` and `public-audit.json`; exit codes 0 all published steps equal the recount, 1 a published record or the `tally_completed` event differs, 2 the inputs cannot be recounted under this rule, 4 nothing to compare because the election is not tallied yet). Alternatively recount independently with Droop `meek-prf` using the `.blt` file the script writes (7h).[^fn104]

### Rekor Transparency Log Attestation

When configured by operators, Astra writes Rekor transparency-log attestations for critical public election events and exports their metadata in `public-audit.json`.

Attested events: `election_started`, `election_end_extended`, `chain_head_checkpoint`, `election_closed` and `tally_completed`. `quorum_reached` is deliberately not attested.

How attestation runs:
- The event writers (start, extension, close, tally) make one attempt when the event is written. The start attempt runs before any credential email is queued. None of them ever blocks the action on a Rekor failure, and the vote path never calls Rekor.
- `election_lifecycle_automation` (hourly, via `operations_hourly`) retries every unattested entry once per run (`attest_pending_entries()`). It runs even when `ELECTION_LIFECYCLE_AUTOMATION_ENABLED` is off, and after the due transitions so an outage cannot delay them.
- When Rekor answers "already exists" (HTTP 409, for example on a retry after a lost response), the entry's log index and integrated time are fetched from Rekor (`GET /api/v1/log/entries/<id>`) and stored with its id, since the verifier compares both with the export. If that fetch fails, the attempt counts as failed. The same sweep also completes entries stored with an id but without index or time (the 1.0-era code left those, for example the close of production election 2), a few per run; it writes only those two columns.
- Each failed attempt (on write or in the sweep) increments `AuditLogEntry.rekor_failure_count`. After `ELECTION_REKOR_SWEEP_MAX_FAILURES` failures (default 72, so about three days) the sweep gives up on that entry. Entries that were abandoned can be retried by resetting `rekor_failure_count` to 0 once Rekor is back.
- An abandoned entry stays unattested and holds back the later entries of its election (they are not signed while an earlier one is unattested, so Rekor's order stays the order of the events), so `verify-audit-log.py` reports that election `invalid` (a required or finished-election entry carries no attestation). It does not heal by itself. Operators: set `rekor_failure_count` back to 0 on every abandoned entry (`UPDATE core_auditlogentry SET rekor_failure_count = 0 WHERE rekor_log_id IS NULL AND rekor_failure_count >= <ELECTION_REKOR_SWEEP_MAX_FAILURES>`) once Rekor is reachable and let the next hourly sweep attest them in id order; then re-download `public-audit.json` and rerun the verifier. A checkpoint that can no longer be attested in time is not a reason to delete it: the published file would then differ from what voters downloaded earlier.
- The sweep does not sign a stale `election_started`, `election_closed` or `tally_completed` entry: one whose row is older than `ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS` (default 6 hours). It writes an ERROR log line instead (`rekor.stale_entry_not_attested audit_entry_id=... election_id=... event_type=... created_at=...`; it repeats on every hourly sweep until the row is dealt with) and leaves the entry unattested, with its failure counter untouched. The point is that the sweep signs whatever the database holds: without this limit, someone who rewrote the close row and cleared its Rekor id would get the forgery signed with Astra's real key at the next sweep. The age is read from the row's own `timestamp`, which a database writer can also set, so this limit stops a careless forger, not a determined one. What does hold up against one is the verifier's comparison of Rekor's integrated time with the `transitioned_at` inside the attested payload, and the Rekor search below. An outage that lasts longer than the limit therefore leaves the start, close or tally unattested (and the election `invalid` for the verifier) unless an operator raises the setting on purpose, up to but not beyond the verifier's tolerance of 7 hours; treat such an election as one to explain publicly.
- The attestations of an election form a chain. Every message of version 2 holds `previous_digest`: the SHA-256 digest of the election's previous entry of an attested type (`election_started`, `election_end_extended`, `chain_head_checkpoint`, `election_closed`, `tally_completed`), the one with the next lower id, or `null` for the first. The digest is part of the signed message, so it is fixed when an entry is signed. "Previous" counts an entry whether or not it was signed: an entry the sweep abandoned or refused as stale stays in the chain, and the entries after it commit to the digest it will have if it is signed later (so resetting `rekor_failure_count` on an abandoned entry restores a consistent chain). `rekor_attestation_failed` and `rekor_attestation_disabled` rows are not attested types and are not in the chain; they are informational only and a deleted or invented one is not detected by it. The chain exposes a removed, inserted, reordered or rewritten entry that has later entries committed after it. It does not protect the last entry of the chain, nor stop a rewritten tail from being signed anew (see "What this does not guarantee").
- The sweep attests in id order so that Rekor's integrated times follow the order of the events. An event writer's own attempt therefore steps aside (the entry stays for the sweep) while an earlier, not yet abandoned entry of the same election is unattested, so after an outage the entries are attested up to an hour later than they could have been.
- A public `rekor_attestation_failed` row is written on an entry's first failure only, never per attempt, so the log does not publish when each retry ran. Its payload is withheld from the export. The failure log lines (`Rekor attestation failed for audit entry id=...`) carry the detail.
- Once per day, the first sweep at or after 00:00 UTC writes, for each open election whose chain head has moved since its last checkpoint, a public `chain_head_checkpoint` entry (payload `{"chain_head": ...}`) and attests it. The head is the one as it stood at 00:00 UTC, whatever time the sweep ran and whatever voting activity there was. Midnight is the date boundary the export already shows, so a checkpoint does not pin a ballot to a time of day; it only shows on which side of a date a ballot lies. At the edges of the voting window a 00:00 slot less than 24 hours after `start_datetime` or less than 24 hours before `end_datetime` writes nothing (an election that starts or ends close to midnight UTC would otherwise pin its first or last ballots), and `end_datetime` is the one at the time of the sweep, so an extension changes which slots qualify. It narrows the window in which stored ballots could be rewritten unnoticed between the start and close attestations. Checkpoints are skipped when attestation is not configured.
- `election_end_extended` carries only the previous and new end datetimes. Its digest is public in Rekor, so turnout figures in it could be brute-forced out of the digest while voting is open. (Entries written by code older than 2026-12-19 may still carry turnout counts; the audit page no longer shows them.)
- When attestation is not configured (empty endpoint or key), each election start writes a public `rekor_attestation_disabled` entry, so an unattested election is visible to auditors. The dev stack in `docker-compose.yml` has no Rekor configured, so development and test elections never reach the public log.

What this guarantees:
- Time-of-existence evidence in an append-only public log for each attested event message.
- Tamper evidence for what was signed: an entry that was signed and has later entries cannot be changed, removed or reordered without the chain, and so the verifier, noticing.

What this does not guarantee:
- It does not prove completeness of all election events.
- It does not prevent Astra from choosing which events to publish.
- It does not stop a second, conflicting close or tally from being signed. Astra's app holds the signing key and signs what its database says, so anyone who can write to the database can have a forged `election_closed` (or `tally_completed`) signed with the real key. The original, honest entry stays in Rekor, but nothing in the export points at it. The defences are detection, not prevention: the sweep's age limit, the verifier's timing check and the Rekor search by key below. **Write access to the application database must be treated like access to the signing key.**

#### The signer key

Anyone can create a valid Rekor entry with their own key, so an entry only means something when it was signed by Astra's key. The key is made known out of band from the audited site in three ways:

- The attested `election_started` payload carries it (`rekor_signer_public_key`, PEM), so the signed start message commits to it and every later entry of that election must use the same key. This alone is circular (the key vouches for itself), hence:
- The expected fingerprint is published here and embedded in `verify-audit-log.py` (`TRUSTED_SIGNER_SHA256`). The fingerprint is the SHA-256 of the key's DER SubjectPublicKeyInfo: `openssl pkey -pubin -in rekor-signing-key.pub -outform DER | sha256sum` (derive the public key with `openssl pkey -in rekor-signing-key.pem -pubout`). Production fingerprint: **`036c59f9dac46e992f862449234d71c27bfe068c4a64b12e96f247fd5d0a287d`**, computed by the maintainers from the production key with `openssl pkey -in /etc/astra/rekor-signing-key.pem -pubout -outform DER | sha256sum`. The development key (`99f3b7b9...`) must never be listed as the production expectation. If `TRUSTED_SIGNER_SHA256` were empty, `verify-audit-log.py` could reach at best `untrusted_local_only`. On a key rotation, add the new fingerprint to the tuple and keep the old one for elections already attested.

Verification approaches:
- Script check: `verify-audit-log.py` recomputes each canonical event digest, requires `election_started` and `election_closed` to be attested, and (online, the default) fetches each entry from an https URL on an allow-listed Rekor host (`rekor.sigstore.dev`; redirects are refused), requires the logged hash to equal the digest and the entry's public key to be the pinned one and the one committed in `election_started`. Any failed fetch, missing URL or mismatch is a failure. It also checks the chain of version 2 messages (each commits to the previous attested event, so a removed, inserted or reordered attestation fails every digest after it), that integrated times never go backwards in event order, and that the start, close and tally were logged no more than 7 hours after (and not more than 5 minutes before) the `transitioned_at` in their attested payload. The 7 hours are the sweep's 6-hour age limit plus an hour for an hourly run that was slow; an honest signature cannot be later. A later one makes the election `invalid`, because it is how a forged entry, re-signed after the fact, looks. This check reads `transitioned_at` from the same payload the signature covers, so a forger who rewrites that time too gets past it; only the search below finds that forger. Results: `valid` (exit 0), `invalid` (exit 1) and `untrusted_local_only` (exit 4: offline run, or no key pinned). It does not verify Rekor's signatures or inclusion proofs, to stay standard-library only.
- Full verification (signature and inclusion proof), per entry: `rekor-cli verify --uuid <uuid>` checks the inclusion proof and signed entry timestamp. To check the signature over the message itself, rebuild the canonical message (below) into a file, take the base64 `spec.signature.content` from `rekor-cli get --uuid <uuid> --format json` (decode it into a file) and the key from `rekor_signer_public_key`, then run `rekor-cli verify --artifact message.json --signature message.sig --public-key signer.pub --pki-format x509`, or `openssl dgst -sha256 -verify signer.pub -signature message.sig message.json`. These commands are not exercised by the repository's tests.
- Entry inspection: run `rekor-cli get --uuid=<uuid>` or open `timestamping.rekor_entry_url`.
- Checkpoints: `verify-ballot-chain.py` checks that every attested `chain_head_checkpoint` head is on the ballot chain, in order.

Canonical message for digest recomputation is (`timestamping.canonical_message_version` says which):
- Version 2 (current): `{"election_id": <election.id from public-audit.json>, "event_type": <event_type>, "payload": <exported_payload>, "previous_digest": <digest of the previous event of an attested type in the export, or null for the first>}`. The election id stops an attestation of one election being presented as another's; `previous_digest` chains them. Version 2 has not been in production before this form, so there is no other form of it.
- Version 1 (entries attested before version 2): `{"event_type": <event_type>, "payload": <exported_payload>}`.
- Serialized as JSON with `sort_keys=True`, `separators=(",", ":")`, UTF-8 encoded, then SHA-256 hashed. `verify-audit-log.py` handles both versions.
- The `election_started` payload of a version 2 election includes `genesis_chain_hash`, `chain_version`, `config_manifest`, `config_manifest_sha256` and (when attestation is configured and the key is readable) `rekor_signer_public_key`, so the attestation commits to the count configuration, the chain origin and the signer.

#### Searching Rekor for a second close or tally

The chain and the timing checks all start from the export, which comes from the database. The one thing a database writer cannot touch is Rekor: every message Astra's key ever signed is in the public log, including the original close when a forged one was signed later. So list everything signed by Astra's key around the election and make sure each entry is accounted for.

1. Save the public key from the attested `election_started` payload (`rekor_signer_public_key`) as `astra-rekor.pub`, and check its fingerprint against the one published above: `openssl pkey -pubin -in astra-rekor.pub -outform DER | sha256sum`.
2. List the entries signed by that key. With `rekor-cli`:

   ```
   rekor-cli search --rekor_server https://rekor.sigstore.dev --public-key astra-rekor.pub --pki-format x509
   ```

   The same through the REST API (the key goes in base64-encoded as the PEM text):

   ```
   curl -s -X POST https://rekor.sigstore.dev/api/v1/index/retrieve \
     -H 'Content-Type: application/json' \
     -d "{\"publicKey\": {\"format\": \"x509\", \"content\": \"$(base64 -w0 astra-rekor.pub)\"}}"
   ```

   Both return entry UUIDs (the API as a JSON list).
3. For every UUID, fetch the entry and print when it was logged and which message digest it carries, keeping the ones from the election window, which runs from `election_started.transitioned_at` to a day after the tally (or the close, if it was not tallied):

   ```
   START=$(date -d '<election_started.transitioned_at>' +%s); END=$(date -d '<last event + 1 day>' +%s)
   for uuid in $(curl -s -X POST https://rekor.sigstore.dev/api/v1/index/retrieve \
       -H 'Content-Type: application/json' \
       -d "{\"publicKey\": {\"format\": \"x509\", \"content\": \"$(base64 -w0 astra-rekor.pub)\"}}" | jq -r '.[]'); do
     curl -s "https://rekor.sigstore.dev/api/v1/log/entries/$uuid" |
       jq -r --argjson s "$START" --argjson e "$END" \
         '.[] | select(.integratedTime >= $s and .integratedTime <= $e)
          | [.integratedTime, .logIndex, (.body | @base64d | fromjson | .spec.data.hash.value)] | @tsv'
   done | sort -n
   ```
4. Compare the digests with `timestamping.message_digest_hex` of the events in `public-audit.json`. Astra signs for several elections, so entries of other elections appear too; check each against the export of its own election. Every entry must match exactly one published event. An entry that matches none, in particular a second digest logged after the close or tally was first signed, is a signature of a message that is not in the published log: report it as a possible forgery. Two entries for the same event type with different digests are the signature of this attack. One exception: elections attested before version 2 messages (canonical message version 1) also have one `quorum_reached` entry in Rekor, logged when the turnout requirement was met. It is not in the public export, so it matches no published event; its digest can be confirmed by an election manager from the private audit log.

The Rekor index is searched through the public instance's API, so a search can fail or lag a few minutes behind the log; repeat it before concluding that nothing is there. Nothing here is exercised by the repository's tests.

## 10. Key Settings Reference

| Setting | Default | Effect on elections |
|---|---|---|
| `ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS` | `0` in DEBUG, else `60` | Minimum membership age for vote eligibility cutoff. |
| `ELECTION_FREEIPA_CIRCUIT_BREAKER_SECONDS` | `30` | Election FreeIPA circuit-breaker duration setting (seconds). |
| `ELECTION_REKOR_ENDPOINT` | empty | Rekor server URL. Attestation is off unless both this and the signing key are set; an election started without them stays unattested and its audit log says so. |
| `ELECTION_REKOR_SIGNING_KEY` | empty | Private key (PEM) that signs the attested messages; its public key is committed in `election_started` and its fingerprint is pinned in `verify-audit-log.py`. |
| `ELECTION_REKOR_RETRY_COUNT` | `2` | Extra attempts per Rekor request within one attempt. |
| `ELECTION_REKOR_TIMEOUT_SECONDS` | `5` | Timeout of each Rekor request. |
| `ELECTION_REKOR_SWEEP_MAX_FAILURES` | `72` | Failed attestation attempts (hourly) after which the sweep abandons an audit entry. |
| `ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS` | `21600` (6 hours) | Age after which the sweep refuses to sign a start, close or tally entry (it logs ERROR instead). Keep it below the verifier's 7 hours. |
| `ELECTION_RATE_LIMIT_BALLOT_VERIFY_LIMIT` | `30` | Max ballot-verify requests per verify window. |
| `ELECTION_RATE_LIMIT_BALLOT_VERIFY_WINDOW_SECONDS` | `60` | Window for ballot-verify rate limiting. |
| `ELECTION_RATE_LIMIT_VOTE_SUBMIT_LIMIT` | `20` | Max vote submissions per user/election within submit window. |
| `ELECTION_RATE_LIMIT_VOTE_SUBMIT_WINDOW_SECONDS` | `3600` | Vote-submit rate-limit window. |
| `ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_LIMIT` | `10` | Max credential-resend operations per admin/election within resend window. |
| `ELECTION_RATE_LIMIT_CREDENTIAL_RESEND_WINDOW_SECONDS` | `600` | Credential-resend rate-limit window. |
| `ELECTION_COMMITTEE_EMAIL` | `elections@almalinux.org` | Reply-to and committee contact in election emails. |
| `ELECTION_VOTING_CREDENTIAL_EMAIL_TEMPLATE_NAME` | `election-voting-credential` | Default template name for credential emails. |
| `ELECTION_VOTE_RECEIPT_EMAIL_TEMPLATE_NAME` | `election-vote-receipt` | Default template name for vote receipt emails. |
| `FREEIPA_ELECTION_COMMITTEE_GROUP` | `election-committee` | Group used to disqualify committee members from candidacy/nomination. |

Settings defaults are defined in Django settings.[^fn73]

## 11. Security Guarantees and Trust Boundaries

### Trust model

Astra's security properties depend on who is trusted and to what degree.

**Trusted — application server operators:** The app server process, application database, and artifact publication pipeline are controlled by operators. Operators can read and write all data before publication. The system cannot detect or prevent operator-level tampering prior to publishing the final public artifacts. The ballot hash chain and audit log provide tamper *evidence* that is detectable after publication, but this is a forensic control, not a preventive one. This includes the Rekor signature: whoever can write to the application database can get a forged record signed with Astra's key, so database write access is as sensitive as the signing key.

**Partially trusted — database administrators with read access:** During the active voting window, a party with direct database read access can correlate ballot rows to voter identities via the join chain `Ballot.credential_public_id → VotingCredential.public_id → VotingCredential.freeipa_username`. This linkage is removed at close time by anonymization (see section 4B). After the election is closed and anonymized, DBA read access to the credential table no longer holds the voter's username, but `Ballot.credential_public_id` still carries the credential id: anyone who also holds a copy of a voter's credential email, or a username-to-credential mapping taken during the voting window, can still find that voter's ballot rows. `Ballot.created_at`, the private `ballot_submitted` timestamps and the mail run recipients have been truncated or scrubbed (see section 4B). Database backups taken before close keep the username linkage and the full timestamps. The system does not provide cryptographic protection against DBA-level read access during the open window; that is an operational access-control responsibility.

**Not trusted — coercers:** Any party attempting to determine or verify how a specific voter voted is treated as an adversary. The system provides inclusion verifiability (a voter can confirm their ballot is in the published set) but does not implement coercion resistance (a voter cannot plausibly deny their submitted ranking if they have disclosed their receipt inputs).

**Out of scope — network adversaries and email providers:** TLS encryption in transit is assumed as an infrastructure baseline and is not documented here. Third-party email providers (SES or configured SMTP) receive credential delivery emails; operators are responsible for the trust model of their chosen email provider.

### What Astra provides

- **Tally integrity:** The Meek STV count is deterministic given the published ballot set, candidate tie-break UUIDs, and the attested count configuration (seats, exclusion groups and the iteration limit `max_iterations`). Tally round artifacts in `public-audit.json` document every round.
- **Inclusion and chain-position verifiability:** Each voter receives `ballot_hash`, `previous_chain_hash`, and `chain_hash` in their receipt email. They can independently recompute their ballot hash from their ranking and nonce, verify the chain update formula, and confirm both that their ballot appears in `public-ballots.json` and that the chain hash at their position matches. Any tampering with an intermediate ballot would conflict with that voter's receipt and cascade to all subsequent voters' `previous_chain_hash` values.
- **Chain integrity:** The full ballot hash chain from genesis to chain head is independently verifiable using the published `verify-ballot-chain.py` script. For a version 2 election the chain covers every stored ranking, weight and replaced receipt (not only the receipt hashes), so a rewritten ranking or weight, or a counted ballot made to look superseded, is detected by anyone holding the two files (that a replacing ballot belongs to the same voter is enforced by the database only); for a version 1 election it covers only the receipt hashes (see section 5). The `election_started` payload includes the chain origin (`genesis_chain_hash`), and the `election_closed` payload includes the chain terminus (`chain_head`). If Astra is configured to use [Sigstore's Rekor](https://docs.sigstore.dev/logging/overview/) (intended default) and Rekor is working, Astra will attempt to attest those events (and other critical events) to Rekor; if Rekor is not configured or attestation fails, the events are still present in `public-audit.json` but may not have Rekor metadata.
- **Post-election auditability:** Public artifacts (`public-ballots.json`, `public-audit.json`) are available from close (the ballots file is stored then; the audit export is live and includes the tally once it runs) and allow third-party review of the count and ballot set. Each ballot is published with its weight so the count can be reproduced; see "Published weights" in section 12 for the privacy cost.
- **Pseudonymization at close:** Direct username-to-ballot linkage is removed at close time.

### What Astra does NOT provide

- **Coercion resistance:** Ballot receipts commit to the voter's ranking. A voter can use their receipt inputs (ballot hash + credential ID + nonce + ranking) to prove to a third party how they voted. The system does not implement mechanisms to deny or obscure a submitted ranking.
- **Pre-close ballot secrecy from infrastructure operators:** During the active voting window, ballot-to-voter links exist in the database and are accessible to parties with database or application admin access. Secrecy during this window is an operational control, not a cryptographic guarantee.
- **Protection from malicious operators with full DB/app access:** The chain and audit log provide tamper evidence after the fact, but do not prevent a party with full database write access from altering history before publication. In particular the app signs automatically with Astra's real key: someone who can write to the application database (production's app user is the RDS master user) can append ballots, rewrite the `election_closed` row and have the forged close signed. Such a forgery is not shown by the verifiers unless it is signed late or the Rekor search above is run. **Treat write access to the application database like access to the signing key.** Closing this fully needs the signing out of the app (a separate signer with its own record of what it signed per election); that is not implemented.

## 12. Operator Guidance: Privacy in Small Elections

The public ballots export (`public-ballots.json`) includes all ballot rows for the election. It does not export per-ballot timestamps/dates, but it is ordered by submission order (database `id`, which is chain order). In elections with small electorates, this can create privacy risks beyond the pseudonymization that close-time anonymization provides.

### Timing-correlation risk

Even when `VotingCredential.freeipa_username` has been nulled at close, an observer who knows when a specific voter was active (for example, from email delivery logs, system access logs, or direct knowledge of the voter's schedule) may be able to correlate likely submission timing to a position in the published ordering. The ballot-verify endpoint intentionally exposes only a submission date (not time) for a specific receipt.

### Published weights

`public-ballots.json` pairs every ranking (including superseded ones) with its ballot weight. Weights follow membership types (seed values: individual 1, mirror 1, platinum 50, gold 15, ruby 5, silver 5, summed across a voter's own and represented organizations' memberships), and sponsors are public, so a ballot with an uncommon weight such as 50 or 15 is attributable to a named sponsor's representative, including every re-vote they made. This is accepted on purpose: being able to reproduce the election result from the published ballots matters more than hiding how a sponsor's representative voted. The vote page states this to voters. Elections already published keep their `public-ballots.json` unchanged.

### Ballot ordering

Ballots in the published export appear in submission order, which is also chain order. The tally reads the counted ballots in that same order (`id`): its totals are sums of rounded products, so a different summation order could change the last digits of the published round data, and a verifier re-running the published ballots must get the same strings. In elections where the full voter list is publicly known and small, and where the voting window is short, the submission sequence itself may narrow the anonymity set, especially if some voters are known to vote immediately on opening.

### Operator recommendations

- **Consider the effective anonymity set** before publishing the ballot ledger. If the electorate is small enough that ballot sequence is highly identifying, the pseudonymized export may be effectively de-anonymizing in practice.
- **Longer voting windows** reduce timing-correlation effectiveness by increasing the number of active voters per time unit.
- **No minimum electorate size is enforced** by Astra. This is an operational judgment. As a rough guideline, elections with fewer than approximately 20 voters should be reviewed carefully before publishing the full ballot ledger publicly, as individual ballots may be correlated to identities even without direct username linkage.
- **Admin-only audit log:** The private `ballot_submitted` audit entries carry the receipt hash and, while the election is open, the exact submit time (the audit page exists only after close and shows managers per-day counts, no hashes or times; the Django admin does not list them; at close their timestamps are truncated to the date). Treat the database rows as sensitive during the open window.
- **Credential delivery timing:** Credential emails are delivered at election start. In very small elections, the time between credential receipt and ballot submission is short for some voters, which may itself be observable from email delivery logs outside Astra's control.

## Auditor Notes

- There is no distinct `published` status in the election model. Publication behavior is derived from `closed`/`tallied` state plus artifact generation and public routes.[^fn74]
- Election retrieval helpers and list/detail views use `Election.objects.active()` which excludes soft-deleted elections (`status="deleted"`).[^fn75]
- The `public-ballots.json` export includes **all** ballots—including superseded (re-voted) and un-counted ones—marked via the `is_counted` field. The chain is not limited to final counted ballots.[^fn43]
- The ballot-verify endpoint intentionally does not reveal ranking, voter IP addresses, or precise timestamps; it exposes only a submission date. This is a deliberate privacy guardrail.[^fn71]
- Rate-limit scoping: vote submission is scoped per (election, username); ballot verification is scoped per client IP address.[^fn50][^fn71]
- Empty-election chain head: if no ballots are cast, the chain head equals the election genesis hash (for version 2, the manifest-derived one). Independent verifiers should account for this case when no ballot rows are present.[^fn41]
- Quorum and closure: a manual close or tally with quorum unmet needs the explicit `confirm_without_quorum` confirmation (section 6); it is not silently allowed. Extension is a separate explicit action. `quorum_reached` is not in `public-audit.json`; auditors compute participation from the published ballots and the election's quorum setting.[^fn49][^fn51]

[^fn1]: [manifest.py](../../astra_app/core/elections_services/manifest.py), `ELECTION_TALLY_ALGORITHM_NAME` and `ELECTION_TALLY_ALGORITHM_VERSION`
[^fn2]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `tally_election` (`result["algorithm"]`)
[^fn3]: [exports.py](../../astra_app/core/elections_services/exports.py), `build_public_audit_export` (the `algorithm` key)
[^fn5]: [urls.py](../../astra_app/core/urls.py), the `elections/...` routes
[^fn6]: [views_elections/edit.py](../../astra_app/core/views_elections/edit.py), `election_edit`
[^fn7]: [start.py](../../astra_app/core/elections_services/start.py), `open_election_for_start` and `record_election_started`
[^fn8]: [urls.py](../../astra_app/core/urls.py), route `election-vote`
[^fn9]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote`
[^fn10]: [views_elections/lifecycle.py](../../astra_app/core/views_elections/lifecycle.py), `election_conclude_api`
[^fn11]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `close_election`
[^fn12]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `tally_election`
[^fn13]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `tally_election`, and [exports.py](../../astra_app/core/elections_services/exports.py), `cached_public_audit_export`
[^fn14]: [views_elections/audit.py](../../astra_app/core/views_elections/audit.py), `election_public_ballots`
[^fn15]: [views_elections/audit.py](../../astra_app/core/views_elections/audit.py), `election_public_audit`
[^fn16]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `_election_reference_datetime`
[^fn17]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `_membership_age_cutoff`
[^fn18]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `_vote_bearing_memberships`
[^fn19]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `_counts_at`
[^fn20]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `eligible_voters_from_memberships`
[^fn21]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `_freeipa_group_recursive_member_usernames`
[^fn22]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `vote_weight_breakdown_for_username`
[^fn23]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `election_committee_disqualification`
[^fn24]: [config/settings.py](../../astra_app/config/settings.py), `FREEIPA_ELECTION_COMMITTEE_GROUP`
[^fn25]: [elections_eligibility.py](../../astra_app/core/elections_eligibility.py), `eligible_nominator_usernames`
[^fn26]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote_submit` (the signed-in user)
[^fn27]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote_submit` (the Code of Conduct check)
[^fn28]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote_submit` (the rate limit)
[^fn29]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `_parse_vote_payload`
[^fn30]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `submit_ballot`
[^fn31]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `_sanitize_ranking` and `_MAX_RANKING_SIZE`
[^fn32]: [models.py](../../astra_app/core/models.py), `Ballot.compute_hash`
[^fn33]: [verify-ballot-hash.py](../../astra_app/core/static/verify-ballot-hash.py), `compute_ballot_hash`
[^fn34]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `submit_ballot` (the nonce)
[^fn35]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `submit_ballot` (the chain head)
[^fn36]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `submit_ballot` (the replaced ballot)
[^fn37]: [models.py](../../astra_app/core/models.py), `Ballot.superseded_by`
[^fn38]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `submit_ballot` (the `ballot_submitted` entry)
[^fn39]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote_submit` (the receipt in the response)
[^fn40]: [emails.py](../../astra_app/core/elections_services/emails.py), `send_vote_receipt_email`
[^fn41]: [tokens.py](../../astra_app/core/tokens.py), `election_genesis_chain_hash`
[^fn42]: [election_chain.py](../../astra_app/core/election_chain.py), `next_chain_hash` (version 1: [tokens.py](../../astra_app/core/tokens.py), `election_chain_next_hash`)
[^fn43]: [exports.py](../../astra_app/core/elections_services/exports.py), `build_public_ballots_export`
[^fn44]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `close_election` (the chain head in `election_closed`)
[^fn45]: [verify-ballot-hash.py](../../astra_app/core/static/verify-ballot-hash.py), `compute_ballot_hash`
[^fn46]: [verify-ballot-chain.py](../../astra_app/core/static/verify-ballot-chain.py), `reconstruct_chain_order` and `verify_chain`
[^fn47]: [models.py](../../astra_app/core/models.py), `Election.quorum`
[^fn48]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `election_quorum_status`
[^fn49]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `election_quorum_status` (the required counts)
[^fn50]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `submit_ballot` (`_evaluate_quorum_after_commit`)
[^fn51]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `require_quorum_or_confirmation`, used by `close_election` and `tally_election` in [close_tally.py](../../astra_app/core/elections_services/close_tally.py)
[^fn52]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the count loop)
[^fn54]: [elections_meek.py](../../astra_app/core/elections_meek.py), `_read_ranking`, `distribute` (B.2.a)
[^fn57]: [elections_meek.py](../../astra_app/core/elections_meek.py), `fillable_seats`, `doom_after` and `complete` inside `tally_meek` (G1-G4)
[^fn58]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (elimination by the lot, `lot_rank`)
[^fn60]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the iteration limit, `iteration_limit_reached`)
[^fn61]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (input validation)
[^fn62]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the empty candidate list)
[^fn65]: [models.py](../../astra_app/core/models.py), `AuditLogEntry`
[^fn66]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `close_election` (the `election_closed` entry)
[^fn67]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the round data)
[^fn68]: [exports.py](../../astra_app/core/elections_services/exports.py), `build_public_audit_export`, and [elections_timestamping.py](../../astra_app/core/elections_timestamping.py), `get_public_payload`
[^fn69]: [views_elections/audit.py](../../astra_app/core/views_elections/audit.py), `_audit_log_page`
[^fn70]: [urls.py](../../astra_app/core/urls.py), route `election-audit-log`
[^fn71]: [views_elections/ballot_verify.py](../../astra_app/core/views_elections/ballot_verify.py), `ballot_verify_api`
[^fn72]: [verify-ballot-chain.py](../../astra_app/core/static/verify-ballot-chain.py), `verify_chain`
[^fn73]: [config/settings.py](../../astra_app/config/settings.py), `ELECTION_ELIGIBILITY_MIN_MEMBERSHIP_AGE_DAYS`
[^fn74]: [models.py](../../astra_app/core/models.py), `Election.Status`
[^fn75]: [models.py](../../astra_app/core/models.py), `ElectionQuerySet.active`
[^fn76]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `extend_election_end_datetime`
[^fn77]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `anonymize_election` (the `election_anonymized` entry)
[^fn78]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `tally_election` (the `tally_failed` entry, through `_record_election_failure` in [_helpers.py](../../astra_app/core/elections_services/_helpers.py))
[^fn79]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `close_election` (the `election_close_failed` entry, through `_record_election_failure` in [_helpers.py](../../astra_app/core/elections_services/_helpers.py))
[^fn80]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `tally_election` (the `tally_completed` entry)
[^fn81]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `close_election` (the `election_close_failed` entry, through `_record_election_failure` in [_helpers.py](../../astra_app/core/elections_services/_helpers.py))
[^fn82]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote_submit` (the credential comparison)
[^fn83]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote_submit` (the credential comparison)
[^fn84]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `extend_election_end_datetime`
[^fn85]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `extend_election_end_datetime` (the `election_end_extended` entry)
[^fn86]: [emails.py](../../astra_app/core/elections_services/emails.py), `send_vote_receipt_email` (the email context)
[^fn87]: [verify-ballot-hash.py](../../astra_app/core/static/verify-ballot-hash.py), the "YOUR BALLOT DETAILS" block
[^fn88]: [models.py](../../astra_app/core/models.py), `Ballot.superseded_by`
[^fn89]: [models.py](../../astra_app/core/models.py), `VotingCredential.generate_public_id`
[^fn90]: [models.py](../../astra_app/core/models.py), `VotingCredential.public_id`
[^fn91]: [views_elections/vote.py](../../astra_app/core/views_elections/vote.py), `election_vote_submit` (the weight check)
[^fn92]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `issue_credentials_at_start_transition`
[^fn93]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `_issue_voting_credentials_from_memberships` (refuses unless the election is open)
[^fn94]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `anonymize_election`
[^fn95]: [models.py](../../astra_app/core/models.py), `Ballot.credential_public_id`
[^fn96]: [models.py](../../astra_app/core/models.py), `VotingCredential.freeipa_username`
[^fn98]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `anonymize_election` (`scrub_election_emails`)
[^fn99]: [ballots.py](../../astra_app/core/elections_services/ballots.py), `anonymize_election` (the credential update)
[^fn103]: [verify-audit-log.py](../../astra_app/core/static/verify-audit-log.py), `verify_audit_log`
[^fn104]: [verify-tally.py](../../astra_app/core/static/verify-tally.py), `count`, `check_published` and `write_blt`
