# Astra AWS Infrastructure (Terraform)

This folder provisions AWS infrastructure for the **astra** Django app.

## What Terraform manages

- One EC2 instance (default `t3.small`) per environment
- Aurora PostgreSQL cluster per environment (not publicly accessible)
- S3 bucket per environment for user uploads (private bucket, accessed via app credentials)
- Staging also provisions a FreeIPA EC2 instance for testing (production uses the real FreeIPA host). The
  FreeIPA security group only allows VPC-internal traffic (no public HTTP/HTTPS/SSH ingress).
- Security group for SSH + HTTP/HTTPS
- User data that installs podman and systemd units for the app + Caddy
- Uses the default VPC and its subnets

## What Terraform does NOT do

- Build/push container images
- Manage secrets outside of Terraform/Ansible (you still need to provide values in `terraform.tfvars`, which is gitignored)

## Environments and state

Environments live under:

- `infra/envs/staging`
- `infra/envs/prod`

Each environment has its own S3 backend key (separate state) in `backend.tf`.

Assumption: the S3 state bucket and DynamoDB lock table already exist:

- `almalinux-astra-terraform-state`
- `terraform-locks`

If you need Terraform to create these for a new account, run the one-time bootstrap stack in `infra/bootstrap` first.

## Providing variables (no more -var / prompts)

Each environment is designed to be applied from its folder (e.g. `infra/envs/prod`).

Terraform automatically loads variable values from a `terraform.tfvars` file in the working directory.
This repo includes per-environment templates you can copy and edit:

- `infra/envs/staging/terraform.tfvars.example`
- `infra/envs/prod/terraform.tfvars.example`

Workflow:

- Copy `terraform.tfvars.example` to `terraform.tfvars` in the same folder
- Fill in values (especially secrets like `db_password`)
- Run Terraform normally; it will pick up the values automatically

Note: `terraform.tfvars` is gitignored (all `*.tfvars` are) to avoid committing secrets.

## Systemd + podman layout

Ansible installs podman and writes systemd units from `infra/systemd`:

- `astra-app@.service` runs two app instances (ports `8001` + `8002`) with `sdnotify=container`.
- `astra-caddy.service` runs Caddy and load-balances to `127.0.0.1:8001` and `127.0.0.1:8002`.

## Edge limits (Caddy and gunicorn)

Each app instance runs gunicorn's threaded worker (`gunicorn.conf.py`: 2 workers x 4 threads, so 16
concurrent requests across the two instances). Caddy protects those threads from slow or oversized
clients (`infra/systemd/Caddyfile.j2`):

- Headers must arrive within 10 s and a whole body within 120 s; idle connections close after 2 min.
- Every request body is read in full by Caddy before the app sees it (`request_buffers`), so a slow
  uploader holds a Caddy connection, never an app thread. The buffer size equals the body cap.
- Body caps: 10 MB by default, 6 MB on the image-upload routes (the app limits images to 5 MB), and
  22 MB on the staff mail attachment/image upload routes (attachments total at most 20 MB). Raise
  `ACCOUNT_INVITATION_MAX_UPLOAD_BYTES`, `IMAGE_UPLOAD_MAX_BYTES` or `MAIL_ATTACHMENTS_MAX_TOTAL_BYTES`
  and these caps must follow.
- Upstream response headers must arrive within 90 s (Cloudflare gives up at 100 s); a timeout counts as
  a failure for Caddy's passive health check.

Browser Sentry events are posted to `/_ci/envelope/`, which Caddy rewrites to
`/api/<project id>/envelope/` on the DSN's ingest host, without cookies or the visitor's address. The
host and project id come from the `sentry_dsn` Terraform variable (the same value as `SENTRY_DSN` in
`astra.env`); without it the route does not exist and browser events are lost. Keep the two in sync.

## Origin exposure

Ports 80 and 443 stay open to the internet (a deliberate choice: no Cloudflare-only security group,
no Authenticated Origin Pulls, no tunnel), so the origin can be reached around Cloudflare. The Caddy
limits above are the protection at the origin. Port 80 stays open for the ACME HTTP-01 challenge.
`caddy_trusted_proxies` makes Caddy believe `CF-Connecting-IP` only from Cloudflare's published ranges
(https://www.cloudflare.com/ips-v4 and /ips-v6), so a direct connection cannot choose the client
address that per-IP throttles use. Cloudflare changes the ranges rarely: compare the lists when
touching this file, update `caddy_trusted_proxies` in `infra/envs/prod/variables.tf`, and rerun
Ansible (the Caddyfile reloads without dropping connections).

## Ansible provisioning

Terraform launches the EC2 instance and then runs `infra/ansible/astra_ec2.yml` via a local-exec
provisioner. You must provide the SSH private key path and (optionally) the SSH user in the env
variables:

- `ansible_private_key_path` (required)
- `ansible_user` (defaults to `ec2-user`)
- `ansible_known_hosts_path` (defaults to `~/.ssh/known_hosts`; ensure the host key is present)

The playbook installs podman, copies the systemd units and Caddyfile, writes `/etc/astra/astra.env`
(if missing), and installs the deployment scripts under `/usr/local/bin`.

## Environment file updates

On provisioning, Ansible writes/updates `/etc/astra/astra.env` and `/etc/astra/caddy.env` based on the
Terraform inputs (database endpoint, S3 settings, FreeIPA settings, etc.).

Sensitive values are passed to Ansible via a local-only Terraform `local_sensitive_file` that is
referenced from `ansible-playbook` using `-e @...json`.

This keeps secrets out of Terraform state output, shell history, and most logs.

### Never quote values in `astra.env`

The app receives the file through `podman run --env-file`, which keeps quotes literally. A quoted
list such as `MEMBERSHIP_EMBARGOED_COUNTRY_CODES='CU,IR,...'` used to lose its first and last entries
silently, so Astra now refuses to start when a value starts and ends with the same quote character.
Write `KEY=value`, with spaces and `<>` as they are. The deploy and rollback scripts only read
`APP_IMAGE` and `PUBLIC_BASE_URL` from the file (they don't source it), so it need not be valid shell.

Fixing an existing host (do this BEFORE deploying an image that has the check, or the app won't start):

```bash
sudo cp -p /etc/astra/astra.env /etc/astra/astra.env.bak
sudoedit /etc/astra/astra.env   # or the sed below
sudo sed -i -E "s/^(FREEIPA_FILTERED_USERNAMES|MEMBERSHIP_EMBARGOED_COUNTRY_CODES)='(.*)'$/\1=\2/" /etc/astra/astra.env
grep -nE "^[A-Za-z_]+=(['\"]).*\1$" /etc/astra/astra.env   # must print nothing; fix any other hit by hand
grep -E '^(FREEIPA_FILTERED_USERNAMES|MEMBERSHIP_EMBARGOED_COUNTRY_CODES)=' /etc/astra/astra.env
```

The embargo line should read `MEMBERSHIP_EMBARGOED_COUNTRY_CODES=CU,IR,KP,MM,RU,VE` (add `SY` if it is
missing; the app's default list is `CU,IR,KP,MM,RU,SY,VE`). Then restart one instance at a time
(`sudo systemctl restart astra-app@1.service`, wait for `/readyz`, then `@2`). Afterwards confirm in the
container: `sudo podman exec astra-app-1 env | grep -E 'EMBARGOED|FILTERED'` shows no quotes. Once the
setting is fixed, re-run the embargoed-members report, which emails the membership committee
(`sudo /usr/local/bin/astra-manage.sh membership_embargoed_members --force`; `--force` because the
digest may already have gone out today), and review any new hits, since Cuba and Venezuela were not
embargoed while the list was broken.

After updating the env file on the host:

```bash
sudo /usr/local/bin/astra-rolling-restart.sh
```

Caddy only needs a restart when its unit or `CADDY_IMAGE` changes; Caddyfile changes reload in place.

## Sponsorship invoice payment details

Sponsorship invoices print the bank/payment instructions from a plain-text file on the host, so they
can only be changed by root, never through the repo or the app. Ansible creates `/etc/astra/invoices/`
and the app units mount it read-only; create the file by hand:

```bash
sudo install -m 0644 -o root -g root /dev/stdin /etc/astra/invoices/payment-details.txt <<'EOF'
Pay by ACH, Wire
Bank: ...
Account Number: ...
EOF
```

and make sure `/etc/astra/astra.env` contains
`SPONSORSHIP_INVOICE_PAYMENT_DETAILS_FILE=/etc/astra/invoices/payment-details.txt`. Until the file exists,
`manage.py check` reports `core.W002` and reminders are sent without invoices.

`operations_daily` emails the FreeIPA admins if the file becomes unreadable, stops mentioning both
"Bank" and "Account Number", or changes in any way since the previous day's check. After editing it on
purpose, expect one "changed" alert the next morning.

## Deployment scripts

Ansible installs the following scripts:

- `/usr/local/bin/deploy-prod.sh` (pull the `APP_IMAGE` channel from `astra.env`, run migrations, restart app instances in order)
- `/usr/local/bin/rollback-prod.sh [--force]` (roll back to the previous digest stored in `/etc/astra/last_app_image`; see "Rollback and the database" below)
- `/usr/local/bin/deploy-prod-sha.sh <sha256|sha256:hash|image@sha256:hash>` (deploy a specific digest)
- `/usr/local/bin/astra-rolling-restart.sh` (restart `astra-app@1`, wait for `/readyz`, then `@2`; also run by the Ansible handler when `astra.env` changes, so Caddy is not restarted)
- `/usr/local/bin/astra-manage.sh <command> [args]` (run `manage.py` in whichever app container is running)

`APP_IMAGE` in `astra.env` is the deploy channel (a tag such as `ghcr.io/almalinux/astra:latest`) and is
never rewritten by the scripts. Each deploy, digest deploy or rollback records the digest it deploys in
`/etc/astra/app-image.env`, which `astra-app@.service` loads after `astra.env` so it wins. "Deploy latest"
therefore always follows the channel, even after a rollback. To change the channel, edit `astra.env` (or
pass `app_image` to Ansible) and run `deploy-prod.sh`. `deploy-prod.sh` keeps `/etc/astra/last_app_image`
(and `last_app_migrations`) pointing at the image that was running before the latest deploy, and leaves
them alone when the image is already running, so a retry does not erase the way back.

### Rollback and the database

`rollback-prod.sh` only swaps the image; it never touches the schema. Each deploy that changes the image
saves the applied migrations to `/etc/astra/last_app_migrations`. Before rolling back, the script lists
the migrations applied since then and stops unless you pass `--force` (it also stops when no snapshot
exists, as on a host whose last deploy predates the snapshot). If the list is empty the old code runs on
the same schema and the rollback needs no flag.

When migrations are listed, the old code may fail or corrupt data on the newer schema. Either:

- restore the database first: Aurora point-in-time restore (new cluster, then point `DATABASE_HOST` at it)
  or a manual snapshot taken before the deploy, then rollback; or
- if every listed migration is additive (new tables or nullable columns), `--force` is usually safe, but
  check each one in the repo first.

Take a manual Aurora snapshot before any deploy that includes migrations; the host has no AWS
credentials, so the deploy scripts can't do it.

Script tests (stubbed podman/systemctl, no host needed): `infra/tests/test_deploy_scripts.sh`. The
`docker/migrate.sh` retry test must run inside the app image, see `infra/tests/test_migrate_retries.sh`.

## Scheduled jobs

Ansible installs systemd timers (UTC), all running `astra-manage@<command>.service`, which calls
`astra-manage.sh`. That picks the first running container of `astra-app-1` / `astra-app-2`, so a
restarting or crash-looping instance doesn't stop the jobs.

| Timer | Runs | When |
| --- | --- | --- |
| `astra-operations-hourly.timer` | `operations_hourly` | every hour |
| `astra-operations-daily.timer` | `operations_daily` | 00:01 daily |
| `astra-operations-weekly.timer` | `operations_weekly` | Wednesdays 00:05 |
| `astra-send-queued-mail.timer` | `send_queued_mail` | 10 s after each run finishes |

Everything a job prints lands in the journal under the tag `astra-<command>`:

```bash
systemctl list-timers 'astra-*'
journalctl -t astra-operations_daily --since today
sudo systemctl start astra-manage@operations_hourly.service   # run one now
```

A failing job starts `astra-manage-failed@<command>.service` (`OnFailure=`), which logs an error line
tagged `astra-manage`. There is no heartbeat or external alert; to notify someone, add a drop-in to
`astra-manage-failed@.service`. The journal only keeps the current boot unless persistent journald is
configured, so check it after a reboot before assuming a job never ran.

`operations_daily` also runs `clearsessions` and `cleanup_mail` (not in dry runs): sent mail, its logs and
its attachments are deleted after `MAIL_RETENTION_DAYS` (default 500). Keep that longer than the longest
election, because an open election's credential mails drive its start/resend de-duplication.

### Moving an existing host from cron to timers

The production host has root crontab entries and a hand-installed `astra-send-queued-mail.timer`/`.service`.
Once Ansible (or the manual copy below) has installed the new units, remove the old schedulers, or the
jobs run twice. Run this from a checkout of the repo, or copy the files over first:

```bash
sudo install -m 0755 infra/ansible/files/astra-manage.sh /usr/local/bin/astra-manage.sh
sudo install -m 0644 infra/systemd/astra-manage@.service infra/systemd/astra-manage-failed@.service \
  infra/systemd/astra-operations-{hourly,daily,weekly}.timer infra/systemd/astra-send-queued-mail.timer \
  /etc/systemd/system/
sudo systemctl disable --now astra-send-queued-mail.timer   # stops the hand-made timer first
sudo rm -f /etc/systemd/system/astra-send-queued-mail.service
sudo crontab -e   # delete every astra line (operations_hourly/daily/weekly and send_queued_mail)
sudo systemctl daemon-reload
sudo systemctl enable --now astra-operations-{hourly,daily,weekly}.timer astra-send-queued-mail.timer
sudo /usr/local/bin/astra-manage.sh clearsessions   # first run clears the 1,900+ session backlog
systemctl list-timers 'astra-*'
```

The first `operations_daily` after this deletes any sent mail older than 500 days.

The daily operations job includes FreeIPA membership reconciliation in report mode by default and alerts members
of the configured `FREEIPA_ADMIN_GROUP` when drift or failures are detected.
