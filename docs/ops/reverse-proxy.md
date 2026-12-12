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
# NPM sends no SNI: the certificate for SNI-less connections must exist, so name one of the
# SITE_ADDRESS entries (for example this machine's LAN address, if it is listed there).
CADDY_DEFAULT_SNI=<one of the SITE_ADDRESS entries>
# NPM's address, as this machine sees it:
FRONT_PROXY_CIDRS=192.168.1.47/32
```

Then `docker compose up -d --force-recreate caddy app worker`.

`FRONT_PROXY_CIDRS` does two things. Caddy passes NPM's `X-Forwarded-For` on only from that
address, and the app skips that address, and only that one, when it reads the client's
address from the header. Without it, every visitor appears to come from NPM, so all users
share one rate limit (the app's and allauth's sign-in limits alike).

NPM itself must see the real client address. If NPM runs in Docker and sees its bridge
gateway (172.17.0.1 and the like) for every visitor, for instance for IPv6 clients through
docker-proxy, fix that in NPM's network setup (host networking, or an IPv6-enabled network).

## Check it

- `https://dev.thelist.video/` loads, with NPM's certificate.
- Browse through NPM from outside your LAN (for example a phone on mobile data), then run
  `docker compose logs app | grep "is private"`. A warning naming NPM's address means
  `FRONT_PROXY_CIDRS` is wrong or Caddy wasn't recreated. Warnings naming LAN machines are
  expected when you browse from the LAN without NPM.
- A dev stack behind NPM is reachable from the internet like production: it accepts
  sign-ups and sends real mail. Give its proxy host an NPM access list (LAN or VPN
  addresses only) unless you mean to share it.
- Passkeys are bound to the host name: one registered on `dev.thelist.video` works only there,
  not on the LAN address.
