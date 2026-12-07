# Running behind Nginx Proxy Manager (or another front proxy)

The chain is: browser → Nginx Proxy Manager (NPM, public certificate) → Caddy on this machine
(port 443, Caddy's own certificate) → app. NPM terminates the public TLS; Caddy still serves the
media files and forwards everything else to the app.

## NPM proxy host

- Domain name: the public name, e.g. `dev.thelist.video` (DNS points at the address NPM is
  reachable on).
- Scheme `https`, forward hostname/IP: this machine's LAN address, forward port `443`.
  Caddy's certificate comes from its internal CA, which NPM doesn't verify by default; leave
  it that way.
- SSL tab: request a Let's Encrypt certificate, and turn on "Force SSL" and HTTP/2.
- Websockets support and caching are not needed.

Proxying to Caddy over plain HTTP (port 80) doesn't work: Caddy redirects it to HTTPS, which
loops back through NPM.

## `.env` on this machine

```
SITE_ADDRESS=dev.thelist.video, <other names you use on the LAN>
ALLOWED_HOSTS=dev.thelist.video,...
CSRF_TRUSTED_ORIGINS=https://dev.thelist.video,...
SITE_URL=https://dev.thelist.video
CADDY_GLOBAL_OPTIONS=local_certs
# NPM's address, as this machine sees it:
CADDY_TRUSTED_PROXIES=192.168.1.47/32
TRUSTED_PROXY_CIDRS=127.0.0.1/32,172.16.0.0/12,192.168.1.47/32
```

Then `docker compose up -d --force-recreate caddy app worker`.

Both proxy settings are needed. Caddy only passes NPM's `X-Forwarded-For` on when it trusts
NPM, and the app only skips NPM's address when it is in `TRUSTED_PROXY_CIDRS`. Without them
every visitor appears to come from NPM, so all users share one rate limit.

## Check it

- `https://dev.thelist.video/` loads, with NPM's certificate.
- After a few requests through NPM, `docker compose logs app | grep "X-Forwarded-For"` shows
  no "ignored: not in TRUSTED_PROXY_CIDRS" warning.
- Passkeys are bound to the host name: one registered on `dev.thelist.video` works only there,
  not on the LAN address.
