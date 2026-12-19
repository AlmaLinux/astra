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

After updating the env file on the host:

```bash
sudo systemctl restart astra-app@1.service astra-app@2.service astra-caddy.service
```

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

- `/usr/local/bin/deploy-prod.sh` (pull latest image, run migrations, restart app instances in order)
- `/usr/local/bin/rollback-prod.sh` (roll back to the previous digest stored in `/etc/astra/last_app_image`)
- `/usr/local/bin/deploy-prod-sha.sh <sha256|sha256:hash|image@sha256:hash>` (deploy a specific digest)

## Cron jobs

Define cron jobs in Terraform using the `cron_jobs` variable. Example:

```hcl
cron_jobs = [
  {
    name    = "operations-hourly"
    minute  = "0"
    command = "podman exec astra-app-1 python manage.py operations_hourly"
  },
  {
    name    = "operations-daily"
    minute  = "0"
    hour    = "0"
    command = "podman exec astra-app-1 python manage.py operations_daily"
  }
]
```

If `minute` or `hour` are omitted, they default to `0` (midnight local time).

The daily operations job includes FreeIPA membership reconciliation in report mode by default and alerts members
of the configured `FREEIPA_ADMIN_GROUP` when drift or failures are detected.
