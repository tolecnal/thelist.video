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

# 4. Firewall for the host's own services: SSH from your admin network / GitLab runner only
ufw default deny incoming
ufw default allow outgoing
ufw allow from <ADMIN_OR_RUNNER_CIDR> to any port 22 proto tcp
ufw enable
ufw status verbose
```

Membership of the `docker` group is equivalent to root on the VM: protect the deploy key
accordingly (step 2).

### Published ports bypass ufw

Docker publishes Caddy's ports through its own iptables rules, which run before ufw's. A ufw
rule such as "443 only from the front proxy" therefore has **no effect** on Caddy. Narrow the
published ports in `.env` instead (step 3):

```dotenv
CADDY_HTTPS_PUBLISH=<VM_LAN_IP>:443:443   # only the interface the front proxy reaches
CADDY_HTTP_PUBLISH=127.0.0.1:80:80        # TLS ends at the front proxy: port 80 stays local
```

To accept HTTPS from the front proxy only, filter in Docker's `DOCKER-USER` chain, which Docker
evaluates before its own rules. A systemd unit re-adds the rule after every boot:

```ini
# /etc/systemd/system/docker-user-firewall.service
[Unit]
Description=Published HTTPS only from the front proxy
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/iptables -I DOCKER-USER -p tcp -m conntrack --ctorigdstport 443 --ctdir ORIGINAL ! -s <FRONT_PROXY_IP> -j DROP

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload && systemctl enable --now docker-user-firewall
iptables -L DOCKER-USER -n   # the DROP rule is listed
```

Check from another LAN machine: `curl -k https://<VM_LAN_IP>/readyz` must time out, while the
site still loads through the front proxy.

## 2. Generate the Deploy SSH Key

Generate a dedicated Ed25519 key pair (for example on your workstation or directly on the VM)
used exclusively by GitLab CI:

```bash
ssh-keygen -t ed25519 -a 64 -N "" -C "gitlab-deploy-thelist-prod" -f /tmp/thelist_deploy_ed25519
```

Install the **public** key on the VM for the `deploy` user, limited to the GitLab runner's
address (`from=`) and without forwarding:

```bash
install -d -m 0700 -o deploy -g deploy /home/deploy/.ssh
printf 'from="<RUNNER_IP>",no-agent-forwarding,no-port-forwarding,no-X11-forwarding %s\n' \
  "$(cat /tmp/thelist_deploy_ed25519.pub)" >> /home/deploy/.ssh/authorized_keys
chown deploy:deploy /home/deploy/.ssh/authorized_keys
chmod 600 /home/deploy/.ssh/authorized_keys
```

Grab the VM's SSH host key for strict host-key verification in CI:

```bash
ssh-keyscan -t ed25519 <VM_IP_OR_HOST>
```

Keep the private key (`/tmp/thelist_deploy_ed25519`) ready for GitLab CI Step 6, then shred/delete
the temporary local copy once saved in GitLab.

## 3. Create `/opt/thelist/.env` on the VM

Generate fresh production secrets (never reuse dev keys):

```bash
# SECRET_KEY (48 random bytes, printed as 96 hex characters)
openssl rand -hex 48

# FIELD_ENCRYPTION_KEYS (Fernet key — store an offline copy in your password manager!)
openssl rand 32 | base64 | tr '+/' '-_'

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
CADDY_HTTPS_PUBLISH=<VM_LAN_IP>:443:443
CADDY_HTTP_PUBLISH=127.0.0.1:80:80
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

# Off-site encrypted backups (docs/ops/backups.md). Set these before real users arrive:
# without them every nightly run is recorded as failed and nothing leaves the VM.
RESTIC_REPOSITORY=<s3:https://endpoint/bucket>
RESTIC_PASSWORD=<long-random-value>
AWS_ACCESS_KEY_ID=<bucket-key-id>
AWS_SECRET_ACCESS_KEY=<bucket-key-secret>
BACKUP_CRON=30 2 * * *
```

> **Important**: Store a copy of `FIELD_ENCRYPTION_KEYS` and `RESTIC_PASSWORD` offline in a
> password manager. Without `FIELD_ENCRYPTION_KEYS`, encrypted MFA secrets, queued emails and
> data exports in the database cannot be decrypted; without `RESTIC_PASSWORD` the backups
> cannot be read.

## 4. Configure the Front Reverse Proxy

See [docs/ops/reverse-proxy.md](reverse-proxy.md) for full details. Summary for `thelist.video`:

- **Domain**: `thelist.video` (DNS `A` / `AAAA` pointing to the front proxy)
- **Forward scheme / target**: `https://<VM_LAN_IP>:443` (never plain HTTP port 80, which loops)
- **TLS**: Let's Encrypt certificate for `thelist.video`, **Force SSL** + **HTTP/2** enabled
- **Client IP forwarding**: Ensure the front proxy passes the real client IP in `X-Forwarded-For`,
  and that `<FRONT_PROXY_IP>/32` in `.env` matches the source IP the VM sees.
- **Access logs**: the privacy policy says IP addresses in logs are shortened. The app and Caddy
  keep no access log, but the front proxy does (Nginx Proxy Manager writes one per proxy host,
  with full addresses). Turn it off for this host, or keep it short and shorten the addresses.
- **HSTS**: the site sends `Strict-Transport-Security` with `includeSubDomains`. Once a browser
  has visited `thelist.video`, it refuses every subdomain, `dev.thelist.video` included,
  unless that subdomain has a certificate the browser trusts (the front proxy's Let's
  Encrypt certificate, or Caddy's local root installed on that machine).

## 5. DNS and mail records

Check these once, and after any change at the DNS or mail provider:

- **DKIM**: exactly one `TXT` record at `resend._domainkey.thelist.video`. Two records with
  different keys make verification depend on which one the receiver picks.
- **DMARC**: `_dmarc.thelist.video` with an `rua=` report address. Raise `p=none` to
  `quarantine` once the reports show only expected senders (docs/ops/mail.md).
- **CAA**: a `CAA` record naming the CA the front proxy uses (for Let's Encrypt:
  `0 issue "letsencrypt.org"`), so no other CA may issue certificates for the domain.
- **Inbound mail**: `LEGAL_CONTACT_EMAIL` (and the address in `SECURITY.md`) must reach you.
  Send a test message from an outside account after any MX change.

```bash
dig +short TXT resend._domainkey.thelist.video   # one record
dig +short TXT _dmarc.thelist.video              # contains rua=
dig +short CAA thelist.video
```

## 6. Configure GitLab CI/CD (`xiro.io` → `python/thelist`)

1. **Who can deploy**: GitLab Free has no protected environments, so the protection is the
   branch. `deploy-production` runs only on `main`, and a manual job on a protected branch can
   be started only by someone allowed to merge to it. Keep `main` protected with push and
   merge for **Maintainers** only, and keep the project's maintainers to people you trust
   with production. "Prevent outdated deployment jobs" (CI/CD → General pipelines) stops an
   older pipeline from deploying over a newer one.
2. **Settings → CI/CD → Variables** (mark all **Protected**, so only protected branches see
   them; mark secrets **Masked**). Environment scope `production` limits them to the deploy
   job; `*` also works, since only `main` pipelines can read protected variables:

   | Variable | Type | Protected | Masked | Value |
   | --- | --- | --- | --- | --- |
   | `DEPLOY_HOST` | Variable | Yes | Yes | VM IP or hostname reachable from the GitLab runner |
   | `DEPLOY_USER` | Variable | Yes | No | `deploy` (default if omitted) |
   | `DEPLOY_PORT` | Variable | Yes | No | `22` (default if omitted) |
   | `DEPLOY_PATH` | Variable | Yes | No | `/opt/thelist` (default if omitted) |
   | `DEPLOY_SSH_KEY` | **File** | Yes | No | Private Ed25519 key from Step 2 |
   | `DEPLOY_SSH_KNOWN_HOSTS` | **File** | Yes | No | Output of `ssh-keyscan -t ed25519 <VM>` from Step 2 |

   *(Optional)* By default `deploy/production.sh` authenticates to the GitLab Container Registry
   with the job's own short-lived token (`CI_REGISTRY_USER` / `CI_REGISTRY_PASSWORD`) and logs
   out right after pulling. If you prefer a dedicated read-only token, create a Project Deploy
   Token with `read_registry` scope and set `DEPLOY_REGISTRY_USER` and `DEPLOY_REGISTRY_TOKEN`.

## 7. First Deploy & Verification

1. On `xiro.io`, open the latest green pipeline on `main` and click **Play** on
   `deploy-production`.
   - The job only runs after `build-image`, `trivy`, `build-backup-image`, and `trivy-backup`
     have all succeeded.
   - It syncs `compose.yaml`, `docker/Caddyfile`, and `docker/postgres/` to `/opt/thelist`
     (leaving `.env` untouched), writes `/opt/thelist/compose.override.yaml` pinned to the exact
     commit SHA, pulls every image (ours, plus the newest builds of the `postgres`, `valkey` and
     `caddy` tags), runs `docker compose up -d --no-build --remove-orphans --wait`, and verifies
     `/readyz` returns HTTP 200. A service whose image changed is recreated, so a deploy can
     restart the database for a few seconds.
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
3. **Backups**: run one by hand and check it on the dashboard ("Last successful backup"):
   ```bash
   cd /opt/thelist && docker compose run --rm backup backup.sh
   ```
   Until `RESTIC_REPOSITORY` and `RESTIC_PASSWORD` are set, every nightly run is recorded as
   **failed** ("not configured") and production data has no off-site copy.

## 8. Monitoring

The admin dashboard shows worker, job and backup health, but only when someone looks. Add:

- an external uptime check (any monitoring service) on `https://thelist.video/readyz`,
  alerting when it is not HTTP 200;
- a look at `/admin/dashboard/` after each deploy, and a weekly glance at "Last successful
  backup";
- a monthly integrity check of the backup repository:
  ```bash
  docker compose run --rm backup restic check --read-data-subset=5%
  ```

Container logs are rotated (5 × 10 MB per container, `logging:` in `compose.yaml`).

## 9. Instant Rollback

Every deploy saves the previous image pin to `/opt/thelist/compose.override.yaml.prev`. To roll
back to the previously deployed commit SHA:

```bash
ssh deploy@<VM_IP_OR_HOST>
cd /opt/thelist
mv compose.override.yaml.prev compose.override.yaml
docker compose up -d --no-build --wait
```

This restores the **images** only. `compose.yaml`, `docker/Caddyfile` and `docker/postgres/`
stay at the newer release; if that release changed them, copy the old versions over from the
old commit (`git show <old-sha>:compose.yaml > /opt/thelist/compose.yaml`, and so on).

> Note: deploys take no backup of their own. Before deploying a release with a destructive
> database migration, run `docker compose run --rm backup backup.sh` on the VM; restore from
> that snapshot if you have to go back (see [docs/ops/backups.md](backups.md)).
