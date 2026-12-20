# Astra Meek STV Elections: Auditor Runbook

This runbook documents how Astra election behavior is implemented in code for Meek STV elections, voter and candidate eligibility, ballot integrity, quorum, and publication.

## 1. Overview

Astra tallies elections with a Meek STV implementation (`tally_meek`) and publishes the algorithm label as `Meek STV (High-Precision Variant)` version `2.0` in tally output (`tally_result["algorithm"]`). Tallies produced by earlier code carry version `1.0`; see section 7k for the differences. Each version has a page for voters and auditors: `/elections/algorithm/1.0/` and `/elections/algorithm/2.0/`.[^fn1][^fn2][^fn3]

The count uses Python `Decimal` arithmetic with precision set to 80 digits in tally execution.[^fn4]

## 2. Election Lifecycle

### Creation and draft

Election workflows are exposed under `/elections/...` endpoints, including edit, vote, conclude, extend, public exports, audit log, and ballot verification.[^fn5]

Draft editing is handled by `election_edit`. Saving draft data stores/updates the election with `status = draft`.[^fn6]

### Open

Starting an election calls `election_start_api` (`/api/v1/elections/<id>/start`), from the Start action on the election detail page's Actions card or on the edit page. On start, Astra:

- Locks the election row.
- Refuses to start (listing every reason, with no credentials issued) if the definition could not be tallied: the end date is not in the future, there are more than 10,000 seats, or an exclusion group's maximum is higher than the number of seats. The editor also rejects the group maximum when saving.
- Sets `start_datetime` to `timezone.now()` before validating and issuing credentials, for a scheduled start too (which may run hours or days after the configured date), so credentials, later eligibility readers and the start entry's `transitioned_at` all use the actual open time. The configured date is kept as `scheduled_for` in the `election_started` entry.
- Sets `status = open`.
- Builds the config manifest (see "Config manifest and chain version" in section 5), stores it on the election with `chain_version = 2`, and derives the chain's genesis hash from it.
- Issues voting credentials.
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
- `public-audit.json` is never stored. It changes after close (tally entries, attestations), so the endpoint builds it live and caches the result keyed by the election's newest public audit row and its number of attested rows; any new row or new attestation produces a fresh build. Elections tallied before this change keep their old stored `public-audit.json` file in storage, but the endpoint no longer redirects to it: it serves the live export, which includes the tally entries.
- Both endpoints send `Cache-Control: public, max-age=60`, so a CDN or browser may serve a copy up to a minute old (after a late attestation, for example).
- Besides `algorithm` and `audit_log`, `public-audit.json` carries an `election` object with `number_of_seats`, `quorum` and `exclusion_groups` (`public_id`, `name`, `max_elected`, `candidate_ids`) and, for chain version 2, the full config manifest (candidates with their `tiebreak_uuid`, rule parameters). With `public-ballots.json` (each ballot's `ranking_candidate_ids`, `weight`, `supersedes` and `superseded_by`; the counted ones are those with `is_counted`) these are everything the count reads. For a version 2 election `verify-ballot-chain.py` checks that the ballots are chained and that the counted set is the one the chain implies, and that the winners in `tally_completed` are manifest candidates and no more than the seats; it does not rerun the count, nor does anything else shipped here. Astra ships no separate recount script: to recount, feed those inputs to `tally_meek` in `astra_app/core/elections_meek.py` (a standard-library-only module; `ballots` are `{"weight", "ranking"}` dicts of the counted rows, `candidates` are `{"id", "name", "tiebreak_uuid"}`, plus `seats`, `exclusion_groups`, and the `epsilon`, `max_iterations` and `tie_tolerance` of the manifest's `tally_rule`) and compare its `elected` list with `tally_completed`. The fields are frozen once the election starts.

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

Submission writes a private `ballot_submitted` audit event and returns receipt fields including `ballot_hash`, `nonce`, `previous_chain_hash`, `chain_hash`, and `email_queued`.[^fn38][^fn39]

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

The post-close model keeps ballots, audit data, and credential rows, but username linkage is removed for non-open elections (`freeipa_username = NULL`). This removes the credential table as a post-close identity linkage surface. It does not unlink ballots from credentials: `Ballot.credential_public_id` keeps the credential id, so a copy of a voter's credential email (or any mapping from usernames to credential ids recorded while voting was open) still identifies that voter's ballot rows after close. Election email templates therefore cannot load remote resources or put the voter's username, email or credential in a tag attribute, and the admin shows election emails without their bodies and hides the `ballot_submitted` audit rows.

Credential rows are created in random (CSPRNG-shuffled) order, so their `id` and `created_at` do not reveal the username order that the voter roll keeps. Elections that were issued credentials before this change have credential rows in alphabetical username order: anyone with database access can sort the roll usernames and zip them with the credential rows, ordered by `id`, to link each voter to their ballots. Astra does not rewrite those rows, and database backups, dumps, WAL archives and replicas taken before the change keep that mapping until they age out.

**System trust boundary:** ballot secrecy during the open voting window depends on access controls to the application database and credential table. This is an operational control, not a cryptographic one. The system does not implement cryptographic ballot unlinkability at submission time.

## 5. Ballot Chain Integrity

Genesis chain hash is election-specific, preventing cross-election chain splicing from a shared genesis. `Election.chain_version` says which rule an election uses (`core.election_chain.election_genesis_hash` applies it):

- **Version 1** (every election started before the config manifest existed; also the model default, so elections created directly in tests or by `elections_reset` use it). The exact preimage string hashed (UTF-8) is `f"election:{election_id}. alex estuvo aquí, dejándose el alma."` and the genesis hash is `sha256(preimage_bytes).hexdigest()`.[^fn41] Past elections keep verifying under this rule: it is never removed.
- **Version 2** (`chain_root_kind = "config_anchor_v2"`; every election started by `open_election_for_start` since the manifest was added). The genesis hash is `sha256(f"election-v2:{election_id}:{config_manifest_sha256}")`, so the chain starts at a commitment to the count configuration.

Next chain hash (`core.election_chain.next_chain_hash`):[^fn42]

- **Version 1:** `sha256(f"{previous_chain_hash}:{ballot_hash}")`. `ballot_hash` can only be recomputed with the voter's secret nonce and credential id, so this chain does **not** cover the rankings and weights in the export: for a version 1 election, only a voter holding the receipt inputs can check what was stored for them.
- **Version 2:** `sha256(f"{previous_chain_hash}:{ballot_hash}:{content_digest}")` where `content_digest = sha256(json.dumps({"ranking": [candidate ids in order], "supersedes": <receipt this ballot replaces, or "">, "weight": weight}, sort_keys=True, separators=(",", ":")))`. Changing a stored ranking, weight or replaced receipt therefore breaks every chain hash after it, and `verify-ballot-chain.py` recomputes it from `ranking_candidate_ids`, `weight` and `supersedes` in `public-ballots.json` (and checks that `ranking` is the manifest's usernames for those ids). The verifier derives the counted set from the `supersedes` fields: a receipt is replaced at most once, by a later row, and each row's `superseded_by` and `is_counted` must be what that implies. Whether the replacing row is the same voter's cannot be seen in the export (credentials are not public); the insert trigger enforces it in the database. `supersedes` is exactly the inverse of the already public `superseded_by`, so it makes no ballot more linkable than it was.

#### Config manifest and chain version

At start the manifest is built (`elections_services.manifest.build_config_manifest`), stored on `Election.config_manifest` (frozen from then on) and written in full, with `config_manifest_sha256` (SHA-256 of its JSON with `sort_keys=True`, `separators=(",", ":")`), into the `election_started` payload, which is attested to Rekor. It holds: `version`, `election_id`, `number_of_seats`, `quorum`, `credential_count` and `eligible_weight_total` (how many credentials were issued and what they weigh in total; a verifier rejects a chain with more counted ballots or more counted weight), `tally_rule` (algorithm name and version, specification, `epsilon`, `max_iterations`, `tie_tolerance`), `candidates` (`id`, `freeipa_username`, `tiebreak_uuid`) and `exclusion_groups` (`public_id`, `name`, `max_elected`, `candidate_ids`).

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

## 7. The Meek STV Count

### a) Quota formula

The quota is recomputed at the start of every iteration from the votes that continuing candidates currently hold (reference Meek):

`quota = (sum of retained_totals over continuing candidates) / (seats + 1)`

The result is not rounded to an integer. Ballot weight that no continuing candidate can take (ballots that rank only eliminated or excluded candidates, or nobody) therefore stops counting towards the quota as soon as it exhausts. In the first iteration every retention factor is `1`, so the quota is the total weight of ballots that rank at least one candidate, divided by `seats + 1`. Each round records the `quota` that applied to it, and `tally_result["quota"]` is the quota of the last iteration.[^fn52]

### b) Keeping multipliers

Retention factors start at `1` for all candidates. For elected continuing candidates, each iteration updates `new_r = quota / incoming` (with the iteration's quota), then clamps to `[0, 1]`.[^fn53]

### c) Computing vote totals

Ballot distribution tracks:

- `incoming[cid] += remaining` when candidate appears in continuing ranking path.
- `portion = remaining * retention[cid]` counted as retained.
- `remaining -= portion` passed to later preferences.[^fn54]

### d) Surplus distribution

Surplus transfer is implicit via retention: elected candidates keep only `quota/incoming` fraction; unretained value continues to lower preferences in ranking order.[^fn55]

### e) Candidate election

Candidates are newly elected when `retained_totals[cid] > quota + epsilon`, that is, when they exceed the quota (a candidate sitting exactly on it is not elected). If more candidates exceed the quota than there are remaining seats, Astra elects only up to the remaining seats, in order of retained total with ties broken by the rules in 7g.[^fn56]

### f) Exclusion rules

Exclusion-group caps take precedence over every other way of filling a seat. When exclusion-group max is reached, unelected members of that group are force-removed from continuing set, retention is set to 0, and exclusion metadata is recorded (`reason = exclusion_group_max_reached`).[^fn57] This check runs after every single election, whichever rule made it: quota, or the exact-fit rule in 7i.

Elimination never makes the open seats unfillable when the caps could still let them be filled. Before eliminating the lowest hopeful candidate, Astra counts how many of the hopeful candidates could still be elected together under the caps (`fillable seats`: candidates are taken in id order and counted while every group they belong to still has room; this is exact when each candidate belongs to at most one group, and a deterministic lower bound for overlapping groups). A hopeful candidate is *needed* if removing them would leave fewer fillable seats than `min(open seats, fillable seats now)`. Needed candidates are skipped when choosing whom to eliminate, so the lowest candidate who is not needed is eliminated instead. The skipped candidates whose total was no higher than the eliminated candidate's are listed in the round as `elimination_protected`, and the audit text says so. If every hopeful candidate is needed (they all fit but there are fewer of them than open seats), nobody is skipped and the lowest is eliminated as usual. If the caps leave fewer electable candidates than open seats even so, the seats stay vacant.

### g) Tie-breaking

Astra tie-breaking is deterministic and rule-ordered. For tied candidate sets, the implementation applies rules in sequence (`_tie_break_rules_trace`):[^fn58]

1. Prior-round retained totals.
2. Current support totals.
3. First-preference votes.
4. Fixed candidate ordering identifier (`tiebreak_uuid`) — a stable UUID set at candidate creation time with `editable=False`.

Rule direction is explicit: election ordering uses highest-first (`prefer_highest=True`); elimination uses lowest-first (`prefer_highest=False`).[^fn59]

**What counts as tied.** Totals are sums of per-ballot rounded products, only converged to about `epsilon`, so two candidates who are mathematically tied can differ in the last digits. Vote totals are therefore compared with a tolerance, `tie_tolerance = 1e-6` (a millionth of a vote; `MEEK_DEFAULT_TIE_TOLERANCE`, published in `tally_result["algorithm"]["tie_tolerance"]` and in the manifest's `tally_rule`). Two totals are tied when they differ by at most `tie_tolerance`. The comparison is always against the extreme of the set being decided (the highest total for election order, the lowest for elimination, and in each of rules 1-3 the best value among the candidates still tied), never between neighbours, so a chain of totals each within the tolerance of the next does not tie its far ends. The same tolerance applies when finding tied sets for election order (including the exact-fit rule, 7i) and for elimination, to the check that lists needed candidates as `elimination_protected` (7f; a skipped candidate is listed when its total is at most the eliminated total plus `tie_tolerance`), and inside rules 1-3. Rule 4 compares identifiers exactly. The totals printed in a `rule_trace` are the unrounded values the count used; two of them can differ in their last digits and still be tied.

The result is the whole tied set in rule order: when an earlier rule isolates one candidate, the others are still ranked by the remaining rules (and finally by `tiebreak_uuid`), never by candidate id. That order decides who is elected first, and so which candidate triggers an exclusion group, when more candidates tie than there are seats.

`tiebreak_uuid` values are per-candidate (`Candidate.tiebreak_uuid`, unique within an election) and are passed into the tally as candidate input data.[^fn100][^fn101] Tie-break decisions are emitted in each round's public tally artifact as `tie_breaks` with per-rule `rule_trace` values, published via `tally_round` events in `public-audit.json`.[^fn67] This means any tie-breaking that actually occurs can be independently verified from the published artifacts alone.

### h) Termination conditions

The count loop stops when any applicable condition is met:

- Seats filled.
- No eligible candidates remain.
- Remaining eligible candidates do not outnumber the remaining seats.
- Numeric convergence stops the inner fixed-point iteration for the current stage: the *total surplus* is below `epsilon` and there were no new elections or forced exclusions in the iteration. The total surplus is the sum, over elected continuing candidates, of `|min(quota, incoming) - retained|`, that is, how many votes their retained totals still have to move to reach their target. It is in votes (published in each round as `total_surplus`), and it is zero exactly when every retention factor is stable. The outer loop can then proceed to election/elimination and may re-enter iteration in a subsequent round if seats remain unfilled.
- Iteration limit: if a stage has not met the stopping rule after `max_iterations` iterations, the stage is ended at the current retention factors instead of failing the tally. The round is marked `iteration_limit_reached = true` and its audit text says so. This is a safety net: a failed tally cannot be retried to a different result. The test suite's randomized elections never reach it.[^fn60]

### i) Special edge cases

Guardrails enforce bounds (seats, ballots, candidates, epsilon, max_iterations, candidate IDs, tiebreak UUID presence).[^fn61]

If candidate list is empty, tally raises `ValueError("must have at least one candidate")`.[^fn62]

If the remaining candidates are no more than the remaining seats (exactly filling them, or fewer), they are elected immediately, with any seats left over staying vacant; no candidate is eliminated while a seat could go to them. This is subject to the exclusion caps in 7f: they are taken one at a time in order of current retained total (ties broken by the rules in 7g, recorded as `election_order` tie-breaks), and a candidate whose group was filled by an earlier one in the same step is force-excluded, leaving that seat vacant. Rounds where this rule elected someone list them in `elected_to_fill_remaining_seats`.[^fn63]

If no candidates remain eligible while seats remain, count completion allows seats to remain vacant (`is_count_complete` logic).[^fn64]

### j) Algorithm Reference Boundaries

In code metadata, Astra identifies its tally implementation as `Meek STV (High-Precision Variant)` version `2.0`.[^fn1][^fn2] The implementation is documented via internal architecture artifacts and code docstrings covering quota, retention updates, convergence conditions, exclusion handling, and tie-breaking rules.

As of this commit, the code does not cite an external formal Meek STV specification text directly.[^fn4] Auditors should treat Astra's internal architecture documentation, the published `public-audit.json` round artifacts, and the tally implementation source as the normative reference for this deployment. The `specification` named in a manifest's `tally_rule` is this file at the commit of the release that started the election.

Convergence parameters: `epsilon` (default `1e-9` votes), `max_iterations` (default `1000`) and `tie_tolerance` (default `1e-6` votes, 7g) are defined as module-level constants (`MEEK_DEFAULT_EPSILON`, `MEEK_DEFAULT_MAX_ITERATIONS`, `MEEK_DEFAULT_TIE_TOLERANCE`) and are included in the `algorithm` key of `tally_result`, published within the `tally_completed` event payload in `public-audit.json`. Independent verifiers can use these to reproduce convergence behavior exactly. A version 2 election counts with the values in its attested manifest (`tally_rule`), not the current constants, and the tally refuses to run if the manifest's algorithm name or version is not the one the code implements; older elections count with the constants. `epsilon` is used twice: as the surplus bound that ends a stage (7h) and as the margin by which a hopeful candidate must exceed the quota to be elected (7e).[^fn4][^fn60]

### k) Algorithm versions

`tally_result["algorithm"]["version"]` says which rules produced a stored tally, and a stored tally is never recomputed when the code changes. Astra does not keep the old rules selectable: to recount a tally, use the rules of the version it carries (the version 1.0 code is at commit `63435b9c`: https://github.com/AlmaLinux/astra/blob/63435b9c/astra_app/core/elections_meek.py). Every election tallied before version `2.0` was released carries `1.0`. Each version has its own page for voters and auditors: `/elections/algorithm/1.0/` and `/elections/algorithm/2.0/` (`/elections/algorithm/` redirects to the current one; the two production tallies still carry that bare URL in their attested payload).

The `audit_text` and `summary_text` stored with each `tally_round` are explanations, not rules. They are not attested and may be worded differently by a later release of the same version; only the numbers and the `tie_breaks` traces are the record. The explanations of a stored tally are never rewritten, so a 1.0 tally keeps its own wording ("quota" reached rather than exceeded, "tied" meaning exactly equal).

| Version | Rules |
|---|---|
| `1.0` | Static integer Droop quota, `floor(total_weight / (seats + 1)) + 1`, over all ballots including those that later exhaust. A hopeful candidate was elected at `retained >= quota - epsilon`; when more reached it in one step than there were seats left, those with the highest totals were elected. Stages ended when the largest retention-factor change was below `epsilon = 1e-28`; after `max_iterations = 200` iterations without that the tally raised and the election stayed `closed`. The exact-fit rule elected all remaining candidates only when they were exactly as many as the open seats, without checking exclusion groups; with fewer, the count went on and eliminated candidates that never reached the quota (leaving seats empty). Elimination ignored group caps, so a cap could be exceeded (brief 083). Ties were exact equality of the stored totals, so mathematically equal totals that differed in the last digits were decided without any tie-break (brief 114); when one of the first three tie-break rules isolated one candidate, the rest of the tied set followed in candidate-id order. The ballots were summed in no fixed order, so a recount can differ from the published figures in the last digits. Recount inputs for a 1.0 election: the counted ballots and candidate names from `public-ballots.json`, the candidates with ids and tie-break UUIDs from the `election_started` entry, and seats and exclusion groups from the `election` object of `public-audit.json`; whether a recount with the 1.0 code reproduces a published result has not been checked end to end. |
| `2.0` | The rules described in this document: reference Meek quota recomputed every iteration (7a), election by exceeding the quota (7e), exclusion caps enforced on every election and respected when eliminating (7f, 7i), stopping rule on total surplus below `epsilon = 1e-9` with `max_iterations = 1000` as a recorded safety net (7h); candidates are never eliminated while they are no more than the open seats (7i); the rest of a tied set is ranked by the remaining tie-break rules (7g); totals within `tie_tolerance = 1e-6` of each other are tied everywhere totals are compared (7g). |

## 8. Audit Report

Audit records are stored in `AuditLogEntry` with `event_type`, JSON `payload`, timestamp, and `is_public` visibility flag.[^fn65]

Observed election event emission in code includes:

- Public: `election_started`, `election_end_extended`, `chain_head_checkpoint`, `election_closed`, `tally_round`, `tally_completed`, plus `rekor_attestation_disabled` and `rekor_attestation_failed` (empty payloads).
- Private (managers only): `quorum_reached`, `ballot_submitted`, `election_credentials_delivered`, `election_anonymized`, `election_close_failed`, `tally_failed`, `election_auto_start_failed`, `election_auto_end_deferred_quorum` and `election_hidden`.[^fn7][^fn38][^fn50][^fn66][^fn77][^fn78][^fn79][^fn80][^fn81][^fn85]

`tally_round` payload includes machine-verifiable round artifacts such as retention factors, retained totals, tie-break traces, exclusions, and generated audit/summary text.[^fn67]

Public audit export contains only `is_public=True` events, strips `actor` from payload, and exports timestamps as dates (`YYYY-MM-DD`).[^fn68]

The web audit-log page is available only after close/tally; non-managers see only public entries, while managers can also view grouped ballot-submission summaries.[^fn69]

## 9. Public Verification

Published verification surfaces:

- `GET /elections/<id>/public/ballots.json`
- `GET /elections/<id>/public/audit.json`
- `GET /elections/ballot/verify/#receipt=<hash>` (the page looks the receipt up with a POST; it is never sent in a URL the server sees)
- `GET /elections/<id>/audit/`[^fn70]

Ballot verify accepts 64-char hex receipts (case-insensitive; normalized to lowercase before matching) and is rate-limited. It reports whether the receipt hash exists, whether it is superseded/final, and the page links to the public ballots JSON (closed/tallied elections) plus the web audit-log page.[^fn71]

Voters can independently verify:

1. Receipt hash recomputation with `verify-ballot-hash.py`.
2. Inclusion and chain consistency with `verify-ballot-chain.py` against published ballots + chain head.[^fn72]
3. Rekor attestation verification with `verify-audit-log.py` against `public-audit.json`: digests, the signer key and the log entries (see "The signer key").[^fn103]

### Rekor Transparency Log Attestation

When configured by operators, Astra writes Rekor transparency-log attestations for critical public election events and exports their metadata in `public-audit.json`.

Attested events: `election_started`, `election_end_extended`, `chain_head_checkpoint`, `election_closed` and `tally_completed`. `quorum_reached` is deliberately not attested.

How attestation runs:
- The event writers (start, extension, close, tally) make one attempt when the event is written. The start attempt runs before any credential email is queued. None of them ever blocks the action on a Rekor failure, and the vote path never calls Rekor.
- `election_lifecycle_automation` (hourly, via `operations_hourly`) retries every unattested entry once per run (`attest_pending_entries()`). It runs even when `ELECTION_LIFECYCLE_AUTOMATION_ENABLED` is off, and after the due transitions so an outage cannot delay them.
- When Rekor answers "already exists" (HTTP 409, for example on a retry after a lost response), the entry's log index and integrated time are fetched from Rekor (`GET /api/v1/log/entries/<id>`) and stored with its id, since the verifier compares both with the export. If that fetch fails, the attempt counts as failed. The same sweep also completes entries stored with an id but without index or time (the 1.0-era code left those, for example the close of production election 2), a few per run; it writes only those two columns.
- Each failed attempt (on write or in the sweep) increments `AuditLogEntry.rekor_failure_count`. After `ELECTION_REKOR_SWEEP_MAX_FAILURES` failures (default 72, so about three days) the sweep gives up on that entry. Entries that were abandoned can be retried by resetting `rekor_failure_count` to 0 once Rekor is back.
- An abandoned entry stays unattested and its election's later entries are attested without it, so `verify-audit-log.py` reports that election `invalid` (a required or finished-election entry carries no attestation, and an entry attested after it may sit out of order). It does not heal by itself. Operators: set `rekor_failure_count` back to 0 on every abandoned entry (`UPDATE core_auditlogentry SET rekor_failure_count = 0 WHERE rekor_log_id IS NULL AND rekor_failure_count >= <ELECTION_REKOR_SWEEP_MAX_FAILURES>`) once Rekor is reachable and let the next hourly sweep attest them in id order; then re-download `public-audit.json` and rerun the verifier. A checkpoint that can no longer be attested in time is not a reason to delete it: the published file would then differ from what voters downloaded earlier.
- The sweep does not sign a stale `election_started`, `election_closed` or `tally_completed` entry: one whose row is older than `ELECTION_REKOR_MAX_ENTRY_AGE_SECONDS` (default 6 hours). It writes an ERROR log line instead (`rekor.stale_entry_not_attested audit_entry_id=... election_id=... event_type=... created_at=...`; it repeats on every hourly sweep until the row is dealt with) and leaves the entry unattested, with its failure counter untouched. The point is that the sweep signs whatever the database holds: without this limit, someone who rewrote the close row and cleared its Rekor id would get the forgery signed with Astra's real key at the next sweep. The age is read from the row's own `timestamp`, which a database writer can also set, so this limit stops a careless forger, not a determined one. What does hold up against one is the verifier's comparison of Rekor's integrated time with the `transitioned_at` inside the attested payload, and the Rekor search below. An outage that lasts longer than the limit therefore leaves the start, close or tally unattested (and the election `invalid` for the verifier) unless an operator raises the setting on purpose, up to but not beyond the verifier's tolerance of 7 hours; treat such an election as one to explain publicly.
- The attestations of an election form a chain. Every message of version 2 holds `previous_digest`: the SHA-256 digest of the election's previous entry of an attested type (`election_started`, `election_end_extended`, `chain_head_checkpoint`, `election_closed`, `tally_completed`), the one with the next lower id, or `null` for the first. The digest is part of the signed message, so it is fixed when an entry is signed. "Previous" counts an entry whether or not it was signed: an entry the sweep abandoned or refused as stale stays in the chain, and the entries after it commit to the digest it will have if it is signed later (so resetting `rekor_failure_count` on an abandoned entry restores a consistent chain). `rekor_attestation_failed` and `rekor_attestation_disabled` rows are not attested types and are not in the chain; they are informational only and a deleted or invented one is not detected by it. The chain exposes a removed, inserted, reordered or rewritten entry that has later entries committed after it. It does not protect the last entry of the chain, nor stop a rewritten tail from being signed anew (see "What this does not guarantee").
- The sweep attests in id order so that Rekor's integrated times follow the order of the events. An event writer's own attempt therefore steps aside (the entry stays for the sweep) while an earlier, not yet abandoned entry of the same election is unattested, so after an outage the entries are attested up to an hour later than they could have been.
- A public `rekor_attestation_failed` row is written on an entry's first failure only, never per attempt, so the log does not publish when each retry ran. Its payload is withheld from the export. The failure log lines (`Rekor attestation failed for audit entry id=...`) carry the detail.
- Once per day, the first sweep at or after 12:00 UTC writes, for each open election whose chain head has moved since its last checkpoint, a public `chain_head_checkpoint` entry (payload `{"chain_head": ...}`) and attests it. The head is the one as it stood at 12:00 UTC, whatever time the sweep ran and whatever voting activity there was, so a checkpoint does not pin a ballot to the hour it was cast, except at the edges of the voting window: a 12:00 slot less than 24 hours after `start_datetime` or less than 24 hours before `end_datetime` writes nothing (an election that starts or ends close to 12:00 UTC would otherwise pin its first or last ballots), and `end_datetime` is the one at the time of the sweep, so an extension changes which slots qualify. It narrows the window in which stored ballots could be rewritten unnoticed between the start and close attestations. Checkpoints are skipped when attestation is not configured.
- `election_end_extended` carries only the previous and new end datetimes. Its digest is public in Rekor, so turnout figures in it could be brute-forced out of the digest while voting is open. (Entries written before this change may still carry turnout counts; the audit page no longer shows them.)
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

- **Tally integrity:** The Meek STV count is deterministic given the published ballot set, candidate tie-break UUIDs, and convergence parameters. Tally round artifacts in `public-audit.json` document every round.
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
[^fn4]: [elections_meek.py](../../astra_app/core/elections_meek.py), `MEEK_DEFAULT_EPSILON` and `tally_meek` (`ctx.prec = 80`)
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
[^fn52]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the quota)
[^fn53]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the retention factor update)
[^fn54]: [elections_meek.py](../../astra_app/core/elections_meek.py), `_distribute_votes`
[^fn55]: [elections_meek.py](../../astra_app/core/elections_meek.py), `_distribute_votes`
[^fn56]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (election by exceeding the quota)
[^fn57]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (`apply_exclusions`)
[^fn58]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (`_tie_break_rules_trace`)
[^fn59]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (`_reorder_with_tie_breaks`, the `prefer_highest` argument)
[^fn60]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the iteration limit, `iteration_limit_reached`)
[^fn61]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (input validation)
[^fn62]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (the empty candidate list)
[^fn63]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (remaining candidates against remaining seats)
[^fn64]: [elections_meek.py](../../astra_app/core/elections_meek.py), `tally_meek` (`is_count_complete`)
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
[^fn100]: [models.py](../../astra_app/core/models.py), `Candidate.tiebreak_uuid`
[^fn101]: [close_tally.py](../../astra_app/core/elections_services/close_tally.py), `tally_election` (the candidates passed to the count)
[^fn103]: [verify-audit-log.py](../../astra_app/core/static/verify-audit-log.py), `verify_audit_log`
