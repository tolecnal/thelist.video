# Mail

The site sends sign-up verification codes, re-authentication codes, password reset links and
account notices (for example "an account with this address already exists", a changed
password or email address, a suspension). Sign-in by emailed code is turned off.

## How mail is sent

- **Queued, not sent on the request:** the app only queues a message (`thelist.mail.backends.QueuedEmailBackend`).
- **The worker delivers it:** the `mail.deliver` task sends each message through the "delivery" mailer.
- **Retries:** a failed delivery is retried for about 12 minutes, which fits inside the 15-minute life of a sign-in code. An address the provider refuses is not retried.
- **No provider configured:** with neither `EMAIL_URL` nor `MAIL_DELIVERY_BACKEND` set, the worker prints each message to its log (`docker compose logs worker`).

## Resend (current provider)

The worker uses Resend's HTTPS API through django-anymail. It does not use SMTP.

```dotenv
MAIL_DELIVERY_BACKEND=anymail.backends.resend.EmailBackend
ANYMAIL_JSON={"RESEND_API_KEY": "re_..."}
DEFAULT_FROM_EMAIL=thelist.video <no-reply@dev.thelist.video>
MAIL_PROVIDER_NAME=Resend
MAIL_PROVIDER_URL=https://resend.com/legal/privacy-policy
```

- **API key:**
  - Use **sending access** only, limited to the one domain the site sends from.
  - `RESEND_API_KEY` is the bare key, starting with `re_`.
  - Never commit the key, and never print `.env`.
- **From address:** `DEFAULT_FROM_EMAIL` must be on a domain verified in Resend. Resend refuses any other sender, and the worker logs the refusal.
- **DNS:** add the records Resend shows for the domain:
  - DKIM (`resend._domainkey`): exactly one record per domain. A second record with an old
    key (left over from re-adding the domain) makes verification hit or miss;
  - SPF and MX on the `send.` subdomain, which handles bounces.
  - A DMARC record on the root domain helps mail reach the inbox. One record covers subdomains too, so it applies to `dev.thelist.video` as well; with no `sp=` tag, a subdomain inherits `p=`.
    - Name: `_dmarc.thelist.video`.
    - Value: `v=DMARC1; p=none; adkim=r; aspf=r` plus an `rua=` report address. Cloudflare's **Email → DMARC Management** creates the record with its own report address.
    - Raise `p=` to `quarantine` once the reports show only Resend and your own mail server sending as the domain.
- **Inbound mail:** the root domain's `MX` decides where mail to `privacy@thelist.video`
  (`LEGAL_CONTACT_EMAIL`, also named in `SECURITY.md`) goes. Make sure it reaches a mailbox
  you read: send a test from an outside account after any change.
- **About page:** `MAIL_PROVIDER_NAME` and `MAIL_PROVIDER_URL` (https only) name the mail provider as a data processor there. The privacy policy covers "our email provider" and transfers outside the EU/EEA, so changing provider needs no policy version bump.

### Dev and production

| | Dev (`dev.thelist.video`) | Production (`thelist.video`) |
|---|---|---|
| Verified domain | `dev.thelist.video` | `thelist.video` |
| API key | sending access, `dev.thelist.video` only | a separate key, `thelist.video` only |
| `DEFAULT_FROM_EMAIL` | `thelist.video <no-reply@dev.thelist.video>` | `thelist.video <no-reply@thelist.video>` |

## Testing delivery

```bash
docker compose exec app python manage.py sendtestemail you@example.com
docker compose logs --since 5m worker | grep mail.deliver
```

1. Run the commands above. The worker log should show the `mail.deliver` job succeeding.
2. Check that the message arrives.
3. If it doesn't, check the Resend dashboard's **Emails** log. It shows refused senders, bounces and suppressions.

## Switching provider

- **Another anymail provider:** set `MAIL_DELIVERY_BACKEND` to its backend and put its settings in `ANYMAIL_JSON`.
- **SMTP:** set `EMAIL_URL` (for example `smtp+tls://user:password@host:587`) and remove `MAIL_DELIVERY_BACKEND`.
- **Either way:** update `MAIL_PROVIDER_NAME` and `MAIL_PROVIDER_URL`, then recreate `app` and `worker`.
