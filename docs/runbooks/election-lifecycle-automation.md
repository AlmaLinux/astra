# Election Lifecycle Automation

`operations_hourly` runs `election_lifecycle_automation` for opted-in elections.

- Automatic start opens a draft election after its configured start time.
- Automatic end closes an open election after its configured end time only when no quorum is required or the required quorum is met. It does not tally the votes.
- The automatic start cannot be switched on for a draft whose end is not after its start, or whose eligible group is unknown.
- An unmet quorum leaves voting open and records one private deferral per scheduled end time.
- An automatic start that is refused (no candidates, an ineligible nominator, an end date already past, FreeIPA unavailable, no eligible voters) is logged at warning level on every hourly attempt, and once per scheduled start time recorded as a private `election_auto_start_failed` audit entry and announced through the `election_auto_start_failed` signal (Mattermost, if a webhook is configured for it). The draft stays due and is retried until it is fixed or started by hand.
- Manual start and conclude actions remain available. A manual conclude below quorum needs an explicit confirmation (`confirm_without_quorum`), unlike the automatic end, which defers. A successful manual action clears the corresponding automatic option.

The same hourly run also keeps the public record up to date for every election, opted in or not, and even when `ELECTION_LIFECYCLE_AUTOMATION_ENABLED=false`: once a day (first run at or after 00:00 UTC) it writes a chain head checkpoint for each open election that has new ballots, and every hour it retries Rekor attestations that have not succeeded. `--dry-run` skips both.

## Control and rollout

Set `ELECTION_LIFECYCLE_AUTOMATION_ENABLED=false` to disable all automatic election transitions globally. Re-enable it by removing the setting or setting it to a true value.

Run the hourly operation in staging without mutation:

```bash
python manage.py operations_hourly --dry-run
```
