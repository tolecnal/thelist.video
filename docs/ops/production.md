# Production Deployment (Debian 13 + Docker + Front Reverse Proxy)

This runbook sets up **thelist.video** on a fresh Debian 13 (trixie) VM with Docker installed,
behind a front reverse proxy (such as Nginx Proxy Manager, HAProxy, or Traefik), deployed via
GitLab CI's manual `deploy-production` job using Trivy-scanned images from the GitLab Container
Registry.

## 1. Prepare the Debian 13 VM

Run as root (or via `sudo`) on the new VM:

```bash
# 1. Create a dedicated non-root deploy user in the docker group
adduser --disabled-password --gecos "thelist deploy" deploy
usermod -aG docker deploy

# 2. Create the install directory owned by deploy
install -d -m 0750 -o deploy -g deploy /opt/thelist

# 3. Enable automatic security updates
apt-get update
apt-get install -y --no-install-recommends unattended-upgrades ufw
dpkg-reconfigure -f noninteractive unattended-upgrades

# 4. Lock down the firewall:
#    - SSH from your admin network / GitLab runner only (adjust CIDRs as needed)
#    - HTTPS (443) ONLY from your front reverse proxy's IP (no direct port 80 needed)
ufw default deny incoming
ufw default allow outgoing
ufw allow from <ADMIN_OR_RUNNER_CIDR> to any port 22 proto tcp
ufw allow from <FRONT_PROXY_IP>/32 to any port 443 proto tcp
ufw enable
ufw status verbose
```

> If your GitLab runner connects over a different network or port, allow SSH from the runner's
> IP as well. Because TLS terminates at the front reverse proxy and forwards to Caddy on port
> `443`, port `80` does not need to be open on the VM.

## 2. Generate the Deploy SSH Key

Generate a dedicated Ed25519 key pair (for example on your workstation or directly on the VM)
used exclusively by GitLab CI:

```bash
ssh-keygen -t ed25519 -a 64 -N "" -C "gitlab-deploy-thelist-prod" -f /tmp/thelist_deploy_ed25519
```

Install the **public** key on the VM for the `deploy` user:

```bash
install -d -m 0700 -o deploy -g deploy /home/deploy/.ssh
cat /tmp/thelist_deploy_ed25519.pub >> /home/deploy/.ssh/authorized_keys
chown deploy:deploy /home/deploy/.ssh/authorized_keys
chmod 600 /home/deploy/.ssh/authorized_keys
```

Grab the VM's SSH host key for strict host-key verification in CI:

```bash
ssh-keyscan -t ed25519 <VM_IP_OR_HOST>
```

Keep the private key (`/tmp/thelist_deploy_ed25519`) ready for GitLab CI Step 5, then shred/delete
the temporary local copy once saved in GitLab.

## 3. Create `/opt/thelist/.env` on the VM

Generate fresh production secrets (never reuse dev keys):

```bash
# SECRET_KEY (64 random hex bytes)
openssl rand -hex 48

# FIELD_ENCRYPTION_KEYS (Fernet key — store an offline copy in your password manager!)
docker run --rm python:3.15-alpine3.24 sh -c \
  'pip install -q cryptography && python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'

# Database & Valkey passwords (run three times: POSTGRES_PASSWORD, APP_DB_PASSWORD, VALKEY_PASSWORD)
openssl rand -hex 24
```

Create `/opt/thelist/.env` (`chmod 600`, owned by `deploy:deploy`):

```bash
install -m 600 -o deploy -g deploy /dev/null /opt/thelist/.env
```

Populate `/opt/thelist/.env` (replace all `<...>` placeholders):

```dotenv
DJANGO_DEBUG=0
SECRET_KEY=<generated-secret-key>
FIELD_ENCRYPTION_KEYS=<generated-fernet-key>

# Separate superuser (backups/migrations) and non-superuser app role (docs/ops/database-roles.md)
POSTGRES_USER=thelist
POSTGRES_PASSWORD=<generated-postgres-superuser-password>
POSTGRES_DB=thelist
APP_DB_USER=thelist_app
APP_DB_PASSWORD=<generated-app-role-password>
DATABASE_URL=postgres://thelist_app:<generated-app-role-password>@postgres:5432/thelist
BACKUP_DATABASE_URL=postgres://thelist:<generated-postgres-superuser-password>@postgres:5432/thelist

# Valkey cache
VALKEY_PASSWORD=<generated-valkey-password>
VALKEY_MAXMEMORY=256mb
CACHE_URL=redis://valkey:6379/0

# Domain, reverse proxy & Caddy (see docs/ops/reverse-proxy.md)
SITE_ADDRESS=thelist.video, <VM_LAN_IP>
CADDY_GLOBAL_OPTIONS=local_certs
CADDY_DEFAULT_SNI=<VM_LAN_IP>
FRONT_PROXY_CIDRS=<FRONT_PROXY_IP>/32
TRUSTED_PROXY_CIDRS=127.0.0.1/32,172.31.250.0/24
ALLOWED_HOSTS=thelist.video
CSRF_TRUSTED_ORIGINS=https://thelist.video
SITE_URL=https://thelist.video
HSTS_PRELOAD=

MEDIA_ROOT=/data/media
LOG_LEVEL=INFO
WEB_WORKERS=2

# Admins & legal contact
ADMIN_EMAILS=<your-admin-email>
LEGAL_CONTACT_EMAIL=privacy@thelist.video

# Outbound mail (docs/ops/mail.md — Resend example shown; or use EMAIL_URL for SMTP)
MAIL_DELIVERY_BACKEND=anymail.backends.resend.EmailBackend
ANYMAIL_JSON={"RESEND_API_KEY": "<resend-sending-only-key>"}
DEFAULT_FROM_EMAIL=thelist.video <no-reply@thelist.video>
MAIL_PROVIDER_NAME=Resend
MAIL_PROVIDER_URL=https://resend.com/legal/privacy-policy

# OAuth providers (create dedicated production apps with callback https://thelist.video/accounts/<provider>/login/callback/)
GOOGLE_CLIENT_ID=<google-prod-client-id>
GOOGLE_CLIENT_SECRET=<google-prod-client-secret>
GITHUB_CLIENT_ID=<github-prod-client-id>
GITHUB_CLIENT_SECRET=<github-prod-client-secret>

# Movie catalog & ratings
TMDB_READ_TOKEN=<tmdb-v4-read-access-token>
MDBLIST_API_KEY=<mdblist-api-key>

# Error tracking (optional)
SENTRY_DSN=<sentry-dsn>
SENTRY_ENVIRONMENT=production
SENTRY_TRACES_SAMPLE_RATE=0

# Off-site encrypted backups (docs/ops/backups.md — leave blank until S3/B2 bucket is ready)
RESTIC_REPOSITORY=
RESTIC_PASSWORD=
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
BACKUP_CRON=30 2 * * *
```

> **Important**: Store a copy of `FIELD_ENCRYPTION_KEYS` (and `RESTIC_PASSWORD` once backups are
> enabled) offline in a password manager. Without `FIELD_ENCRYPTION_KEYS`, encrypted MFA secrets
> and queued emails in the database cannot be decrypted.

## 4. Configure the Front Reverse Proxy

See [docs/ops/reverse-proxy.md](reverse-proxy.md) for full details. Summary for `thelist.video`:

- **Domain**: `thelist.video` (DNS `A` / `AAAA` pointing to the front proxy)
- **Forward scheme / target**: `https://<VM_LAN_IP>:443` (never plain HTTP port 80, which loops)
- **TLS**: Let's Encrypt certificate for `thelist.video`, **Force SSL** + **HTTP/2** enabled
- **Client IP forwarding**: Ensure the front proxy passes the real client IP in `X-Forwarded-For`,
  and that `<FRONT_PROXY_IP>/32` in `.env` matches the source IP the VM sees.

## 5. Configure GitLab CI/CD (`xiro.io` → `python/thelist`)

1. **Settings → CI/CD → Environments**: ensure `production` is protected (only maintainers on
   protected branch `main` can trigger `deploy-production`).
2. **Settings → CI/CD → Variables** (mark all **Protected** and scoped to `production`; mark
   secrets **Masked**):

   | Variable | Type | Protected | Masked | Value |
   | --- | --- | --- | --- | --- |
   | `DEPLOY_HOST` | Variable | Yes | No | VM IP or hostname reachable from the GitLab runner |
   | `DEPLOY_USER` | Variable | Yes | No | `deploy` (default if omitted) |
   | `DEPLOY_PORT` | Variable | Yes | No | `22` (default if omitted) |
   | `DEPLOY_PATH` | Variable | Yes | No | `/opt/thelist` (default if omitted) |
   | `DEPLOY_SSH_KEY` | **File** | Yes | No | Private Ed25519 key from Step 2 |
   | `DEPLOY_SSH_KNOWN_HOSTS` | **File** | Yes | No | Output of `ssh-keyscan -t ed25519 <VM>` from Step 2 |

   *(Optional)* By default `deploy/production.sh` authenticates to the GitLab Container Registry
   using the ephemeral `CI_JOB_TOKEN` and logs out immediately after pulling. If you prefer a
   dedicated read-only token, create a Project Deploy Token with `read_registry` scope and set
   `DEPLOY_REGISTRY_USER` and `DEPLOY_REGISTRY_TOKEN`.

## 6. First Deploy & Verification

1. On `xiro.io`, open the latest green pipeline on `main` and click **Play** on
   `deploy-production`.
   - The job only runs after `build-image`, `trivy`, `build-backup-image`, and `trivy-backup`
     have all succeeded.
   - It syncs `compose.yaml`, `docker/Caddyfile`, and `docker/postgres/` to `/opt/thelist`
     (leaving `.env` untouched), writes `/opt/thelist/compose.override.yaml` pinned to the exact
     commit SHA, pulls the scanned images, runs `docker compose up -d --no-build --remove-orphans --wait`,
     and verifies `/readyz` returns HTTP 200.
2. Verify externally from a device outside your LAN (e.g. mobile data):
   - Open `https://thelist.video/readyz` → `{"status": "ok", "db": "ok", "cache": "ok"}`.
   - Open `https://thelist.video/` → site loads with valid TLS certificate.
   - Check client IP forwarding on the VM:
     ```bash
     cd /opt/thelist && docker compose logs app | grep "is private"
     ```
     There should be no warnings naming your front reverse proxy's IP.
   - Sign up / sign in with your `ADMIN_EMAILS` account, verify email delivery works, enrol a
     passkey or authenticator app (TOTP), and verify `/admin/dashboard/` loads.
   - Test Google and GitHub OAuth sign-in callbacks if configured.
3. **Note on `backup` before S3/B2 is configured**: the `backup` container runs cleanly and stays
   healthy (`crond`), and skips writing snapshots until `RESTIC_REPOSITORY`, `RESTIC_PASSWORD`,
   and storage credentials are filled in (see [docs/ops/backups.md](backups.md)).

## 7. Instant Rollback

Every deploy saves the previous image pin to `/opt/thelist/compose.override.yaml.prev`. To roll
back to the previously deployed commit SHA:

```bash
ssh deploy@<VM_IP_OR_HOST>
cd /opt/thelist
mv compose.override.yaml.prev compose.override.yaml
docker compose up -d --no-build --wait
```

> Note: if a release introduced a destructive database migration, restore from the pre-deploy
> backup snapshot instead (see [docs/ops/backups.md](backups.md)).
