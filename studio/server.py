"""PeakCut web server. Run with:  python -m studio.server

Public pages:  /  /login  /signup          The app:  /app  (signed-in users only)
Everything under /api, /media and /oauth needs a session, except /api/auth/* and /api/public."""
import contextlib
import hashlib
import hmac
import html as _html
import ipaddress
import json
import os
import re
import shutil
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import quote, urlparse

import sqlalchemy as sa
import uvicorn
from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from . import admin as admins
from . import campaign_rules, campaigns, discover
from . import account, load, shortcut, updates
from . import (accounts, agenttools, ai, alerts, analytics, approvals, auth, brain, brand_kits, branding, brands, config,
               connect_links, profile_updates, publish_plans,
               creators, ctx, curation, db, drive,
               facecam_detect, jobs, layouts, live, media, posting, profiles, render, safe,
               styling, subtitles, templates, transcribe, usage, whop, earnings, storage)

from . import tools as _tools  # noqa: E402


def _quiet(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001 - said again, in plain words, when a video needs it
        print(f"  {e}", flush=True)


app = FastAPI(title="Cut it by Ai With Atif", docs_url=None, redoc_url=None, openapi_url=None)
WEB = config.ROOT / "web"
OPEN = ("/api/auth/", "/pub/", "/api/public", "/auth/google/", "/auth/verify", "/brand/", "/assets/", "/webhooks/meta/",
        "/healthz", "/favicon.ico", "/favicon.svg", "/manifest.json", "/robots.txt", "/sitemap.xml",
        "/connect/",
        # OAuth callbacks are public because a bulk connect link is opened in a browser with no dashboard login.
        # Each callback checks its random single-use state and works only for the owner tied to that state.
        "/oauth/youtube/callback", "/oauth/instagram/callback", "/oauth/tiktok/callback", "/oauth/twitch/callback")
PAGES = {"/": "landing.html", "/login": "auth.html", "/signup": "auth.html", "/reset": "reset.html",
         "/legal": "legal.html", "/privacy": "legal.html", "/terms": "legal.html", "/acceptable-use": "legal.html",
         "/data-deletion": "legal.html"}
VIDEO_TYPES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".ts", ".flv"}
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; "
       "frame-src https://player.twitch.tv https://www.youtube-nocookie.com https://player.kick.com; "
       "frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://accounts.google.com")


BOOT = f"{int(time.time()) % 100000:x}"     # part of every sync token, so pages reload their data after a restart


@app.on_event("startup")
async def _more_threads():
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = int(config.env("PEAKCUT_REQUEST_THREADS", "64"))


def _tell_release():
    """Every account that existed before this start gets one bell notice about the new release (once: its ref is
    the release). Pages opened before the update show it too, as their usual notice pop-up, and its link reloads
    the page onto the new version."""
    from . import notices
    time.sleep(20)
    try:
        with db.engine.connect() as c:
            ids = [r[0] for r in c.execute(sa.select(db.users.c.id).where(db.users.c.disabled == sa.false(), db.users.c.created_at < STARTED))]
        for uid in ids:
            notices.add(uid, "update", "Cut it by Ai With Atif has been updated", "Tap to see what's new.", "/whats-new", ref="release:" + config.RELEASE)
    except Exception:  # noqa: BLE001
        traceback.print_exc()


STARTED = time.time()


@app.get("/whats-new")
def whats_new_page():
    """A full page load onto the new version, then its updates (a page from before the update follows this link)."""
    return RedirectResponse("/app/updates", 303)


@app.on_event("startup")
def _startup():
    db.init()
    try:
        from . import safety as _safety
        _cfg = _safety.validate_config()
        for _w in _cfg.get("warnings", []):
            print("\n  Config warning: " + _w, flush=True)
        for _e in _cfg.get("errors", []):
            print("\n  Config error: " + _e, flush=True)
    except Exception:  # noqa: BLE001 - startup validation must never stop the app
        pass
    if config.RELEASE_NOTICE:
        threading.Thread(target=_tell_release, daemon=True).start()
    for f in (config.TMP_DIR / "uploads").glob("*"):      # uploads cut short by a restart
        try:
            f.unlink()
        except OSError:
            pass
    render.install_fonts()
    if _tools.missing():
        print("\n  " + _tools.HELP + "\n", flush=True)
    if not transcribe.REMOTE and config.env("PEAKCUT_FETCH_MODEL", "1") != "0":     # the speech model: fetched now, in the background, if it was never downloaded
        from . import fetch_model
        threading.Thread(target=lambda: _quiet(fetch_model.ensure), daemon=True).start()
    try:
        accounts.migrate_tokens()          # encrypt any old plain-text tokens before anything can post
    except Exception as e:  # noqa: BLE001 - a locked or missing key must not stop clips being made
        print(f"\n  Saved sign-ins could not be unlocked: {e}\n  Connect the accounts again, or restore the token key (see"
              " docs/audit/ENCRYPTION_DESIGN_P1_4.md).\n", flush=True)
    jobs.start()
    live.start()
    posting.start()
    from . import agentloop
    agentloop.start()               # moves in-app agent runs while the server is on
    updates.note_version(used_before=any(config.USERS_DIR.glob("*/*")))
    updates.start(idle=_nothing_running)   # looks for a newer PeakCut every minute, in the background
    campaigns.start()               # refreshes Content Rewards campaigns every 30 minutes, in the background
    drive.start()                   # saves clips and the daily report to Google Drive, in the background
    discover.warm_up()
    try:
        from . import operations as _operations
        _operations.start()
    except Exception:  # noqa: BLE001 - optional patrol must never stop the app
        pass


# ================================================================ the gate: who is asking, and are they allowed
class Gate:
    """Runs before every request: finds the signed-in user, blocks what needs sign-in, blocks cross-site form
    posts, caps upload size and adds security headers."""

    def __init__(self, app):
        self.inner = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        req = Request(scope)
        path, method = scope["path"], scope["method"]

        async def deny(status, msg, redirect=None):
            no_keep = {"Cache-Control": "private, no-store"}      # never kept by a browser or CDN
            resp = RedirectResponse(redirect, 303, headers=no_keep) if redirect else JSONResponse({"detail": msg}, status, headers=no_keep)
            await resp(scope, receive, send)

        # An agent uses a token of its own, never the owner's browser session, and only at /api/agent/v1/.
        # Anywhere else an agent header is refused: no agent reads the dashboard's data or the owner's keys.
        agent_path = path.startswith(agenttools.PATH)
        if not agent_path and not config.AGENT_ACCESS and (req.headers.get("x-agent-token")
                                                          or req.headers.get("x-peakcut-agent")):
            return await deny(403, "Agent access is off. Use an agent token at /api/agent/v1/ instead.")
        if method not in ("GET", "HEAD", "OPTIONS"):
            if not _from_here(req):
                return await deny(403, "Cross-site requests are not allowed.")
            # Only the upload may be big. Everything else is a small form, and is cut off at 256 KB whatever its
            # headers claim, so nobody can fill the server's memory by posting junk (signed in or not).
            piece = method == "PUT" and path.startswith("/api/upload/")
            cap = ((min(config.MAX_UPLOAD_MB, config.UPLOAD_PART_MB) if piece else config.MAX_UPLOAD_MB) + 8) * 1024 * 1024 \
                if path == "/api/upload" or piece else 256 * 1024
            if method == "POST" and path.endswith("/logo") and path.startswith(("/api/my-campaigns/", "/api/creators/")):
                cap = 26 * 1024 * 1024          # a campaign's logo: a picture, a GIF or a short video (MAX_LOGO_MB)
            try:
                if int(req.headers.get("content-length") or 0) > cap:
                    return await deny(413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB." if path == "/api/upload"
                                      else "That logo is too big. The limit is 25 MB." if path.endswith("/logo") else "That request is too large.")
            except ValueError:
                return await deny(400, "Bad request.")
            seen, inner_receive = 0, receive

            async def receive():
                nonlocal seen
                m = await inner_receive()
                if m["type"] == "http.request":
                    seen += len(m.get("body", b""))
                    if seen > cap:
                        raise HTTPException(413, "That request is too large.")
                return m

        is_open = path in PAGES or any(path.startswith(p) for p in OPEN)
        admin_area = path == "/admin" or path.startswith(("/admin/", "/api/admin/"))
        if config.ACCOUNTS:
            cookie = req.cookies.get(auth.COOKIE, "")
            user = auth._sess.get(auth._h(cookie)) if cookie and not admin_area else None      # remembered: no database, no thread hop
            user = user[1] if user and time.time() - user[0] < auth.SESS_FOR else (
                await run_in_threadpool(auth.user_for, cookie, admin_area) if cookie else None)
        else:
            # No sign-in: whoever opens the page is the owner. Because nothing else stands in the way, the page
            # must have been asked for by its real address (a number, "localhost", or the address in settings),
            # so another website cannot reach it through a made-up name that points at this machine.
            if not _own_address(req.headers.get("host", "")):
                return await deny(403, "Open Cut it by Ai With Atif by its own address.")
            if path == "/" or path == "/reset" or path.startswith("/auth/"):
                return await deny(303, "", redirect="/app")
            if path.startswith("/api/auth/") and path != "/api/auth/me":
                return await deny(404, "Not Found")
            user = auth._local or await run_in_threadpool(auth.local_user)
        if admin_area:
            # The admin area does not exist for anyone else: same "not found" whether signed out or a normal user.
            if not user or not user.is_admin:
                return await deny(404, "Not Found")
            if method not in ("GET", "HEAD"):
                # changes must come from our own pages: the browser has to say so, and it has to match
                if not _from_here(req, must_say=True):
                    return await deny(403, "Cross-site requests are not allowed.")
        if not user and not is_open:
            if path == "/app" or path.startswith("/app/"):
                return await deny(401, "", redirect="/login")
            return await deny(401, "Please sign in.")
        if user and not user.is_admin and not admin_area and not await run_in_threadpool(_confirmed, user.id):
            # an account whose email is not confirmed yet gets nowhere: the app sends it back to sign in, where it
            # is told to confirm; the rest answers "confirm your email first"
            if path == "/app" or path.startswith("/app/"):
                return await deny(303, "", redirect="/login?confirm=1")
            if not is_open:
                return await deny(403, "Confirm your email first. We sent you a link.")
            user = None if path in ("/login", "/signup") else user
        if user and path in ("/login", "/signup"):
            return await deny(303, "", redirect="/app")
        scope.setdefault("state", {})["user"] = user
        if user and path in ("/api/upload", "/api/upload/start") and method == "POST":
            # decided before a single byte of the file is accepted: verified, has a free slot, has disk space
            def allowed():
                with ctx.as_user(user.id):
                    _need_verified(); _job_slots(); _quota()                     # noqa: E702
            try:
                await run_in_threadpool(allowed)
            except HTTPException as e:
                return await deny(e.status_code, e.detail)
        if user and path.startswith("/api/") and not auth.seen_recently(user.id):
            await run_in_threadpool(auth.touch, user.id)

        unchanged = False

        async def send_with_headers(message):
            nonlocal unchanged
            if unchanged:                       # the browser's copy is current: send no body at all
                if message["type"] == "http.response.body" and not message.get("more_body"):
                    await send({"type": "http.response.body", "body": b""})
                return
            if message["type"] == "http.response.start":
                h = message.setdefault("headers", [])
                if method == "GET" and message.get("status") == 200:
                    tag = next((v.decode("latin-1") for k, v in h if k.lower() == b"etag"), "")
                    have = req.headers.get("if-none-match", "")
                    if tag and have and tag.removeprefix("W/") in [x.strip().removeprefix("W/") for x in have.split(",")]:
                        unchanged = True
                        message["status"] = 304
                        h[:] = [(k, v) for k, v in h if k.lower() not in (b"content-length", b"content-type", b"content-encoding")]
                h += [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                      (b"referrer-policy", b"strict-origin-when-cross-origin"), (b"content-security-policy", CSP.encode()),
                      (b"permissions-policy", b"camera=(), microphone=(), geolocation=()")]
                if config.HTTPS:
                    h.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                if path.startswith("/api/"):
                    h.append((b"cache-control", b"no-store"))
                elif message.get("status", 200) >= 300 and not any(k.lower() == b"cache-control" for k, _ in h):
                    # redirects and errors are never kept by a CDN: a "not found" for a clip that is still being
                    # made, or a sign-in redirect, must not be shown to anyone later
                    h.append((b"cache-control", b"private, no-store"))
                if path.startswith(("/app", "/admin", "/api/", "/auth/", "/reset", "/media/", "/connect/")):
                    h.append((b"x-robots-tag", b"noindex, nofollow"))
            await send(message)

        if agent_path:
            # A token is the whole identity here: no cookie, no sign-in. The token belongs to one user, and
            # only server.py's agent routes can be reached this way.
            if not config.ACCOUNTS and not _own_address(req.headers.get("host", "")):
                return await deny(403, "Open Cut it by Ai With Atif by its own address.")
            who = await run_in_threadpool(agenttools.identify, req.headers.get("x-agent-token", ""))
            if not who:
                return await deny(401, "That agent token is missing, wrong, or turned off.")
            who_token = agenttools._who.set(who)
            uid_token = ctx._uid.set(who["user_id"])
            try:
                return await self.inner(scope, receive, send_with_headers)
            finally:
                ctx._uid.reset(uid_token)
                agenttools._who.reset(who_token)

        token = ctx._uid.set(user.id if user else None)
        try:
            if user and path == "/api/sync" and method == "GET":
                # By far the most common request. When nothing of this user's changed it is answered right here:
                # no worker thread, no database, no disk. Anything else falls through to the normal route.
                quick = _sync_unchanged(req.query_params.get("v", ""))
                if quick is not None:
                    return await JSONResponse(quick)(scope, receive, send_with_headers)
            await self.inner(scope, receive, send_with_headers)
        finally:
            ctx._uid.reset(token)


app.add_middleware(Gate)


class Compress:
    """gzip for text responses. Videos and images are already compressed and need byte ranges, so they pass through."""
    def __init__(self, app):
        from starlette.middleware.gzip import GZipMiddleware
        self.plain, self.gzip = app, GZipMiddleware(app, minimum_size=800, compresslevel=6)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        media = path.startswith(("/media/", "/api/upload")) or path.endswith((".mp4", ".jpg", ".png", ".webp", ".ico"))
        await (self.plain if scope["type"] != "http" or media else self.gzip)(scope, receive, send)


app.add_middleware(Compress)


class RequestId:
    """Gives each web request a correlation id for the ops log, and echoes it back in x-request-id."""

    def __init__(self, app):
        self.inner = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        raw = ""
        for k, v in scope.get("headers") or []:
            if k.lower() == b"x-request-id":
                raw = v.decode("latin-1", "ignore")
                break
        rid = re.sub(r"[^A-Za-z0-9_.:-]", "", raw)[:40] or os.urandom(6).hex()
        token = ctx.set_request_id(rid)

        async def send_rid(message):
            if message["type"] == "http.response.start":
                h = message.setdefault("headers", [])
                if not any(k.lower() == b"x-request-id" for k, _ in h):
                    h.append((b"x-request-id", rid.encode("latin-1")))
            await send(message)

        try:
            return await self.inner(scope, receive, send_rid)
        finally:
            ctx.reset_request_id(token)


app.add_middleware(RequestId)


class HeadAsGet:
    """HEAD is answered like GET without the body. Without this every page said 405 to HEAD, and site checkers
    (Google's app verification among them) read that as "the home page is unresponsive"."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if scope["type"] != "http" or scope.get("method") != "HEAD" or path.startswith(("/api/", "/oauth/", "/logout")):
            return await self.app(scope, receive, send)      # pages only: a HEAD never starts a sign-in or an action
        done = False

        async def headers_only(msg):
            nonlocal done
            if msg["type"] == "http.response.start":
                await send(msg)
            elif msg["type"] == "http.response.body" and not done:
                if not msg.get("more_body"):
                    done = True
                    await send({"type": "http.response.body", "body": b"", "more_body": False})
            else:
                await send(msg)
        await self.app(dict(scope, method="GET"), receive, headers_only)


app.add_middleware(HeadAsGet)


# Cloudflare's published address ranges (cloudflare.com/ips). PEAKCUT_CDN_RANGES replaces them if they ever change.
_CDN_RANGES = None


def _from_cdn(addr: str) -> bool:
    global _CDN_RANGES
    import ipaddress
    if _CDN_RANGES is None:
        ranges = config.env("PEAKCUT_CDN_RANGES") or (
            "173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 "
            "190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 "
            "104.24.0.0/14 172.64.0.0/13 131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32 2405:b500::/32 "
            "2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32")
        _CDN_RANGES = [ipaddress.ip_network(r) for r in ranges.replace(",", " ").split()]
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in n for n in _CDN_RANGES)


# Private and local addresses: the only places a reverse proxy in front of PeakCut can sit.
_PROXY_CIDRS = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16",
                "::1/128", "fc00::/7", "fe80::/10")
_PROXY_RANGES = [ipaddress.ip_network(r) for r in _PROXY_CIDRS]


def _trust_proxy() -> bool:
    return (config.env("PEAKCUT_TRUST_PROXY") or "").strip().lower() not in ("", "0", "false", "no")


def _valid_ip(text: str) -> str:
    """The address as text if it really is an IP address, otherwise ""."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return ""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


def _from_proxy(addr: str) -> bool:
    clean = _valid_ip(addr)
    if not clean:
        return False
    ip = ipaddress.ip_address(clean)
    return any(ip in n for n in _PROXY_RANGES)


def _ip(request: Request) -> str:
    """The visitor's address, used for rate limits. The connection's own address, or the one the proxy in front
    reports (PEAKCUT_TRUST_PROXY). If that connection comes from the CDN, the CDN's header names the real visitor
    (PEAKCUT_CLIENT_IP_HEADER). The header is believed only when the CDN really sent the request, so nobody can
    pick their own address by sending it themselves.

    The proxy adds the address it saw at the END of X-Forwarded-For. Everything before that was written by the
    visitor, so only the last entry is believed, and only when the connection came from a proxy on a private address."""
    direct = request.client.host if request.client else ""
    peer = direct
    fwd = ",".join(request.headers.getlist("x-forwarded-for"))
    if _trust_proxy() and fwd and _from_proxy(direct):
        peer = _valid_ip(fwd.rsplit(",", 1)[-1].strip()) or direct
    named = config.env("PEAKCUT_CLIENT_IP_HEADER")
    if named and request.headers.get(named) and _from_cdn(peer):
        return _valid_ip(request.headers[named].split(",")[0].strip()[:64]) or peer
    return peer


def _from_here(req, must_say=False) -> bool:
    """Did this change come from PeakCut's own page, and not from another website?

    The browser's own answer is trusted first: it marks every request "same-origin" or not, and a web page cannot
    fake that mark. Comparing the page's address with the address the request arrived at is only the fallback,
    because that comparison goes wrong when something in between rewrites either of them (a proxy, an antivirus
    web shield, a browser extension), which made every save fail with "Cross-site requests are not allowed"."""
    if (req.headers.get("sec-fetch-site") or "").lower() == "same-origin":
        return True
    origin = (req.headers.get("origin") or "").rstrip("/").lower()
    if not origin:
        return not must_say
    return urlparse(origin).netloc == (req.headers.get("host") or "").lower() or origin == config.PUBLIC_URL.lower()


def _own_address(host: str) -> bool:
    """Is this the address PeakCut is really reached by? A number (127.0.0.1, 192.168.1.20), "localhost", or the
    host in PEAKCUT_PUBLIC_URL."""
    import ipaddress
    name = host.strip().lower()
    name = name[1:name.index("]")] if name.startswith("[") and "]" in name else name.rsplit(":", 1)[0] if ":" in name else name
    if name in ("localhost", urlparse(config.PUBLIC_URL).hostname or "") or name.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def _me(request: Request):
    return request.state.user


def _confirmed(uid: str) -> bool:
    try:
        return auth.is_verified(uid)
    except Exception:  # noqa: BLE001 - can't tell right now: let them in rather than lock everyone out
        return True


def _admin(request: Request):
    """The signed-in admin, read from the database for this very request. Anyone else gets "not found"."""
    u = getattr(request.state, "user", None)
    if not u or not u.is_admin or u.disabled:
        raise HTTPException(404)
    return u


def _req_admin(request: Request) -> bool:
    """Is this browser signed in as an admin? Public link pages ask this too."""
    u = getattr(request.state, "user", None)
    return bool(u and u.is_admin and not u.disabled)


def _link_admin(request: Request, row: dict) -> bool:
    """Can this browser use a closed platform through this link? Only an admin, and only on the admin's own link."""
    u = getattr(request.state, "user", None)
    owner = str((row or {}).get("user") or "")
    return bool(u and u.is_admin and not u.disabled and owner and str(u.id) == owner
                and accounts.user_is_admin(owner))


def _need_verified():
    if not auth.is_verified(ctx.uid()):
        raise HTTPException(403, "Confirm your email first. We sent you a link when you signed up; you can send a new one from the banner at the top.")


# ================================================================ pages
def _page(name, shared=False):
    """A page. The browser keeps its copy and asks each time whether it has changed; when it has not, the answer
    is a few bytes ("not modified") instead of the whole page again. Signed-in pages are never kept by anything
    in between (a proxy or CDN), only by the person's own browser."""
    return FileResponse(WEB / name, headers={"Cache-Control": ("public" if shared else "private") + ", no-cache"})


_LANDING: dict = {}


@app.get("/")
def landing():
    f = WEB / "landing.html"
    m = f.stat().st_mtime
    if _LANDING.get("m") != m:
        html = f.read_text(encoding="utf-8").replace("{{SITE}}", config.PUBLIC_URL)
        _LANDING.update(m=m, html=html, etag='"' + hashlib.md5(html.encode()).hexdigest() + '"')
    # fresh for five minutes; after that a CDN or browser may show its copy while it quietly fetches the new one
    return HTMLResponse(_LANDING["html"], headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=86400",
                                                   "ETag": _LANDING["etag"]})


@app.get("/robots.txt")
def robots():
    return Response("User-agent: *\nAllow: /\nDisallow: /app\nDisallow: /api/\nDisallow: /auth/\nDisallow: /reset\nDisallow: /media/\n"
                    f"\nSitemap: {config.PUBLIC_URL}/sitemap.xml\n", media_type="text/plain",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/sitemap.xml")
def sitemap():
    day = time.strftime("%Y-%m-%d")
    pages = [("/", "1.0", "weekly"), ("/signup", "0.8", "monthly"), ("/login", "0.4", "monthly"), ("/terms", "0.3", "yearly"),
             ("/privacy", "0.3", "yearly"), ("/acceptable-use", "0.2", "yearly")]
    body = "".join(f"<url><loc>{config.PUBLIC_URL}{u}</loc><lastmod>{day}</lastmod><changefreq>{c}</changefreq>"
                   f"<priority>{p}</priority></url>" for u, p, c in pages)
    return Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                    + body + "</urlset>", media_type="application/xml", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/login")
@app.get("/signup")
def auth_page():
    return _page("auth.html", shared=True)


@app.get("/reset")
def reset_page():
    return _page("reset.html", shared=True)


LEGAL = {
    "privacy": ("Privacy Policy", "How Cut it by Ai With Atif collects, uses and protects your data, including Google user data, cookies and your privacy rights."),
    "terms": ("Terms of Service", "The terms for using Cut it by Ai With Atif, the AI clipping tool for streams and videos: accounts, availability and liability."),
    "acceptable-use": ("Acceptable Use Policy", "What you may and may not do with Cut it by Ai With Atif, the AI stream clipping tool."),
    "data-deletion": ("Data deletion", "How to remove your connected accounts and delete your Cut it by Ai With Atif data."),
}


@app.get("/legal")
@app.get("/privacy")
@app.get("/terms")
@app.get("/acceptable-use")
@app.get("/data-deletion")
def legal_page(request: Request):
    """Public, so Google's app review (and anyone) can read them. Business name, law and contact come from settings."""
    import html as _h
    page = request.url.path.strip("/") or "privacy"
    if page == "legal":
        page = "privacy"
    title, desc = LEGAL[page]
    contact = config.CONTACT_EMAIL
    who = (f'<a href="mailto:{_h.escape(contact)}">{_h.escape(contact)}</a>' if contact
           else "the contact details on our website")
    name = _h.escape(config.LEGAL_NAME or "Cut it by Ai With Atif")
    law = (f"the laws of {_h.escape(config.LEGAL_COUNTRY)}" if config.LEGAL_COUNTRY
           else "the laws of the country where Cut it by Ai With Atif's operator is established")
    out = (_LEGAL_HTML or (WEB / "legal.html").read_text(encoding="utf-8"))
    for k, v in {"{{CONTACT}}": who, "{{PAGE}}": page, "{{PAGE_PATH}}": page, "{{SITE}}": _h.escape(config.PUBLIC_URL),
                 "{{NAME}}": name, "{{LAW}}": law, "{{TITLE}}": title, "{{DESC}}": desc, "{{EXPIRY}}": ""}.items():
        out = out.replace(k, v)
    return HTMLResponse(out, headers={"Cache-Control": "public, max-age=3600"})


_LEGAL_HTML = ""


@app.get("/app")
@app.get("/app/{rest:path}")
def app_page(rest: str = ""):
    """Every app address (/app/videos, /app/creators/<id>/setup ...) is the same page; it shows the right view."""
    return _page("index.html")


@app.get("/admin")
@app.get("/admin/{rest:path}")
def admin_page(request: Request, rest: str = ""):
    _admin(request)
    return _page("admin.html")


def _nothing_running() -> bool:
    """No recording, video, clip or upload in progress: a safe moment to restart for an update."""
    if live.active():
        return False
    for j in jobs.all_jobs():
        if j["status"] in ("queued", "running") or any(k.get("status") in ("queued", "rendering") for k in j.get("clips", [])):
            return False
    try:
        return not any(time.time() - f.stat().st_mtime < 120 for f in (config.TMP_DIR / "uploads").rglob("*"))
    except OSError:
        return True


# ---------------------------------------------------------------- Cut it by Ai With Atif as an app: an icon to open it, and closing it
def _own_computer(request: Request):
    _admin(request)
    if config.ACCOUNTS or not _on_this_computer(request) or Path("/.dockerenv").exists():
        raise HTTPException(409, "This only works on the computer Cut it by Ai With Atif runs on.")


@app.post("/api/app/shortcut")
def app_shortcut(request: Request):
    _own_computer(request)
    try:
        return {"made": shortcut.create(config.PORT)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, str(e)[:200] or "The icon couldn't be made.")


@app.post("/api/app/quit")
def app_quit(request: Request):
    _own_computer(request)
    if not _nothing_running():
        raise HTTPException(409, "Something is still recording or being made. Stop it, or wait for it to finish.")
    threading.Timer(1.0, os._exit, args=(0,)).start()
    return {"ok": True}


@app.post("/api/update/install")
def update_install(request: Request):
    _admin(request)
    ok, why = updates.can_install()
    if not ok:
        raise HTTPException(409, why)
    updates.install_soon()
    return updates.state()


@app.put("/api/update/auto")
def update_auto(request: Request, body: dict = Body(...)):
    _admin(request)
    updates.set_auto(bool(body.get("on")))
    return updates.state()


@app.get("/api/update")
def update_get(request: Request):
    _admin(request)
    return {**updates.state(), "found": updates.latest()}


@app.get("/healthz")
def healthz(request: Request):
    from . import safety as _safety
    try:
        with db.engine.connect() as c:
            c.execute(sa.text("select 1"))
    except Exception:
        raise HTTPException(503, "Database is not reachable.")
    comps = {"database": "ok", "posting_mode": _safety.publish_mode(), "test_mode": _safety.test_mode(),
             "worker": "ok" if getattr(posting, "_loop_ok", True) else "off"}
    try:
        free = shutil.disk_usage(str(config.DATA_DIR)).free / 1e9
        reserve = float(config.env("PEAKCUT_STORAGE_RESERVE_GB", "1") or 1)
        comps["storage"] = {"free_gb": round(free, 2), "status": "ok" if free > reserve else "low"}
    except Exception:
        comps["storage"] = {"status": "unknown"}
    try:
        from . import drive as _drive
        comps["drive"] = "connected" if _drive.connected() else ("ready" if _drive.ready() else "off")
    except Exception:
        comps["drive"] = "unknown"
    try:
        from . import campaigns as _campaigns
        st = _campaigns.status() or {}
        comps["campaign_fetcher"] = {"status": "ok" if st.get("ok") else ("off" if not st.get("enabled") else "error"),
                                     "last_checked_text": st.get("last_checked_text") or ""}
    except Exception:
        comps["campaign_fetcher"] = {"status": "unknown"}
    base = {"ok": True, "components": comps}
    # From inside the server only (no proxy in between): what is running, so a restart is never done blind. Loading
    # the job files in another process can't tell: it reads every live recording as already paused.
    if request.client and request.client.host in ("127.0.0.1", "::1") and not request.headers.get("x-forwarded-for"):
        busy = [j for j in jobs.all_jobs() if j["status"] in ("queued", "running")]
        return {**base, "live": len(live.active()), "videos": len(busy),
                "clips_waiting": sum(1 for j in jobs.all_jobs() for k in j.get("clips", []) if k.get("status") in ("queued", "rendering"))}
    return base


@app.get("/brand/{name}")
def brand(name: str):
    if not re.fullmatch(r"[\w\-]+\.(svg|png|ico|webp|jpg|mp4|css)", name) or not (WEB / "brand" / name).is_file():
        raise HTTPException(404)
    media_type = "text/css" if name.endswith(".css") else None
    return FileResponse(WEB / "brand" / name, media_type=media_type, headers={"Cache-Control": "public, max-age=604800, stale-while-revalidate=86400"})


@app.get("/assets/{name}")
def asset(name: str):
    if not re.fullmatch(r"[\w\-]+\.js", name) or not (WEB / name).is_file():
        raise HTTPException(404)
    return FileResponse(WEB / name, media_type="text/javascript", headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800"})


@app.get("/favicon.ico")
def favicon():
    return RedirectResponse("/brand/favicon.svg", 308)


@app.get("/favicon.svg")
def favicon_svg():
    f = WEB / "brand" / "favicon.svg"
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"})


@app.get("/manifest.json")
def manifest():
    f = WEB / "manifest.json"
    if not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=86400"})


# ================================================================ sign up, sign in, sign out
@app.get("/api/public")
def public_config():
    from . import mailer
    return {"google": auth.google_ready(), "mail": mailer.ready(), "verify_email": config.VERIFY_EMAIL}


def _signed_in(request: Request, user, first: bool, redirect=None):
    token = auth.start_session(user.id, _ip(request), request.headers.get("user-agent", ""))
    resp = RedirectResponse(redirect, 303) if redirect else JSONResponse({"user": auth.public(user)})
    resp.set_cookie(**auth.cookie_args(token))
    return resp


@app.post("/api/auth/signup")
def signup(request: Request, body: dict = Body(...)):
    try:
        auth.throttle("signup:" + _ip(request), 8, 3600)
        user, first = auth.signup(str(body.get("email", "")), str(body.get("password", "")), str(body.get("name", "")))
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    if not auth.is_verified(user.id):
        auth.send_verify(user)
        return {"confirm": True, "email": user.email}        # not signed in: the email has to be confirmed first
    return _signed_in(request, user, first)


@app.post("/api/auth/resend-verification")
def resend_verification(request: Request):
    u = _me(request)
    if not u:
        raise HTTPException(401, "Please sign in.")
    if auth.is_verified(u.id):
        return {"verified": True}
    try:
        auth.throttle("verify:" + u.id, 3, 900)
    except auth.AuthError:
        raise HTTPException(429, "We've sent a few already. Check your spam folder, or try again in 15 minutes.")
    from . import mailer
    return {"sent": auth.send_verify(u), "mail_ready": mailer.ready()}


@app.get("/auth/verify")
def verify_email(request: Request, t: str = ""):
    try:
        auth.verify_link(t)
    except auth.AuthError as e:
        return RedirectResponse("/login?verify_error=" + quote(str(e)), status_code=303)
    return RedirectResponse("/login?verified=1", status_code=303)


@app.post("/api/auth/forgot")
def forgot_password(request: Request, body: dict = Body(...)):
    email = str(body.get("email", "")).strip().lower()
    try:
        auth.throttle("forgot-ip:" + _ip(request), 10, 3600)
        auth.throttle("forgot:" + email, 3, 3600)
    except auth.AuthError as e:
        raise HTTPException(429, str(e))
    auth.forgot(email)
    return {"ok": True}   # the same answer whether or not the account exists


@app.post("/api/auth/reset")
def reset_password(request: Request, body: dict = Body(...)):
    try:
        auth.throttle("reset-ip:" + _ip(request), 20, 3600)
        user = auth.reset_password(str(body.get("token", "")), str(body.get("password", "")))
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    return _signed_in(request, user, False)


@app.post("/api/auth/login")
def login(request: Request, body: dict = Body(...)):
    email = str(body.get("email", ""))
    try:
        auth.throttle("login-ip:" + _ip(request), 30, 600)
        auth.throttle(f"login:{email.strip().lower()[:254]}:{_ip(request)}", 8, 600)
        auth.throttle("login:" + email.strip().lower()[:254], 60, 600)
        user = auth.login(email, str(body.get("password", "")))
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    if not user.is_admin and not _confirmed(user.id):
        try:                                            # a fresh link, a few at most
            auth.throttle("verify:" + user.id, 3, 900)
            auth.send_verify(user)
        except auth.AuthError:
            pass
        return JSONResponse({"confirm": True, "email": user.email}, status_code=403)
    return _signed_in(request, user, False)


@app.post("/api/auth/logout")
def logout(request: Request):
    auth.end_session(request.cookies.get(auth.COOKIE, ""))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def me(request: Request):
    return {"user": auth.public(_me(request)) if _me(request) else None}


@app.post("/api/auth/password")
def change_password(request: Request, body: dict = Body(...)):
    if not _me(request):
        raise HTTPException(401, "Please sign in.")
    try:
        auth.throttle("pw:" + _me(request).id, 6, 600)
        auth.change_password(_me(request).id, str(body.get("current", "")), str(body.get("new", "")),
                             keep_token=request.cookies.get(auth.COOKIE, ""))
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/auth/google/start")
def google_start(next: str = "/app"):
    if not auth.google_ready():
        raise HTTPException(404)
    url, state = auth.google_url(next)
    resp = RedirectResponse(url)
    # the sign-in can only be finished by the browser that started it
    resp.set_cookie("g_state", state, max_age=900, httponly=True, samesite="lax", secure=config.HTTPS, path="/auth/google")
    return resp


@app.get("/auth/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error or not code or not state or not hmac.compare_digest(request.cookies.get("g_state", ""), state):
        return RedirectResponse("/login?error=google", 303)
    try:
        auth.throttle("google:" + _ip(request), 30, 600)
        user, first, nxt = auth.google_finish(code, state)
    except auth.AuthError:
        return RedirectResponse("/login?error=google", 303)
    return _signed_in(request, user, first, redirect=nxt)


# ================================================================ app status
@app.get("/api/status")
def status(request: Request):
    from . import notices
    me_ = _me(request)
    return {"user": auth.public(me_), "update": updates.latest() if me_.is_admin else None, "updater": updates.state() if me_.is_admin and (updates.latest() or updates.auto_on()) else None,
            "updated": updates.updated() if me_.is_admin else None, "accounts": config.ACCOUNTS, "disk_full": load.disk_full(), "no_ffmpeg": bool(_tools.missing()), "links": {"repo": config.REPO_URL, "follow": config.FOLLOW_URL}, "ai": usage.brief(), "unread": notices.unread(),
            "tour": not accounts.settings()["tour_done"], "ask_rating": _ask_rating(),
            "youtube": accounts.youtube_ready(), "connect": {p: accounts.can_connect(p) and (accounts.app_open(p) or bool(getattr(me_, "is_admin", False))) for p in accounts.PLATFORM_NAMES}, "open": {p: accounts.can_connect(p) and accounts.app_open(p) for p in accounts.PLATFORM_NAMES},             "publishing": posting.stop_status(), "max_upload_mb": config.MAX_UPLOAD_MB, "upload_part_mb": config.UPLOAD_PART_MB, "max_batch": config.MAX_ACTIVE_JOBS_PER_USER,
            "styles": {k: v["label"] for k, v in render.STYLES.items()}, "layouts": render.LAYOUTS, "speech": _speech_brief(),
            "aspects": list(layouts.ASPECTS.keys()), "templates": list(styling.TEMPLATES),
            "cap_langs": brain.CAP_LANGS,
            "waiting_posts": posting.waiting(), "posted_posts": posting.posted(), "release": config.RELEASE}


def _speech_brief() -> dict:
    """Which spoken languages can be transcribed here: for the language choice when adding a video."""
    from . import fetch_model
    return {k: {"label": m[0], "size_mb": m[3], "state": fetch_model.status(k)} for k, m in fetch_model.MODELS.items()}


def _ask_rating() -> bool:
    """Ask for stars once, after someone's 5th finished clip. Only on a site with accounts: on your own computer
    there is nobody else to tell."""
    if not config.ACCOUNTS or accounts.settings().get("rated"):
        return False
    try:
        return sum(1 for j in jobs.list_jobs() for k in j.get("clips", []) if k.get("status") == "done") >= 5
    except Exception:  # noqa: BLE001
        return False


@app.post("/api/rating")
def send_rating(request: Request, body: dict = Body(...)):
    from . import feedback
    u = _me(request)
    try:
        auth.throttle("rating:" + u.id, 10, 3600)
        if body.get("skip"):
            accounts.save_settings({"rated": True})
            return {"ok": True}
        out = feedback.rate(u.id, body.get("stars", 0))
        accounts.save_settings({"rated": True})
        return out
    except (feedback.Refused, ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    except auth.AuthError as e:
        raise HTTPException(429, str(e))


@app.post("/api/rating/{fid}")
def send_rating_more(request: Request, fid: int, body: dict = Body(...)):
    from . import feedback
    u = _me(request)
    try:
        auth.throttle("rating:" + u.id, 10, 3600)
        return {"ok": feedback.rate_more(u.id, fid, body.get("reasons") or [], str(body.get("text", "")))}
    except feedback.Refused as e:
        raise HTTPException(400, str(e))
    except auth.AuthError as e:
        raise HTTPException(429, str(e))


# ================================================================ videos
def _job_or_404(jid: str):
    job = jobs.get(jid) if re.fullmatch(r"[\w\-]{8,60}", jid) else None
    if not job:
        raise HTTPException(404, "No such video")
    return job


def _job_slots():
    from . import tools
    if tools.missing():
        raise HTTPException(503, tools.HELP)
    if jobs.busy_count() >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(429, f"You already have {config.MAX_ACTIVE_JOBS_PER_USER} videos in progress. Wait for one to finish.")


_create_lock = threading.Lock()      # "do I have a free slot?" and "take it" happen together, so bursts cannot slip past the limit
_lookups = threading.BoundedSemaphore(8)   # link and channel previews running at once, whole server
_disk: dict = {}


def _quota():
    """One shared budget: what the drive really has, minus a reserve that is never used. Each account has its own
    limit inside that budget (never more than the budget itself). Measured at most once a minute."""
    if load.disk_full():
        from . import storage
        raise HTTPException(507, storage.full_message())
    from . import storage
    uid = ctx.uid()
    if storage.used_bytes() > storage.budget_bytes():
        raise HTTPException(507, f"PeakCut's storage is full: it keeps {storage.reserve_gb():g} GB of this drive free. "
                                 "Delete some older videos, or move PeakCut's folder to a bigger drive.")
    used = storage.user_used_bytes(uid)
    limit = min(config.MAX_USER_GB, storage.budget_bytes() / 1e9) * 1e9
    if used > limit:
        raise HTTPException(507, "Your storage is full. Delete some older videos to make room.")


def _throttle(key, limit, window, msg="Too many requests at once. Wait a moment."):
    try:
        auth.throttle(key, limit, window)
    except auth.AuthError:
        raise HTTPException(429, msg)


def _lookup(fn, *a):
    """Run a preview lookup, unless the server is already doing as many as it should."""
    if not _lookups.acquire(blocking=False):
        raise HTTPException(429, "Lots of people are looking things up right now. Try again in a few seconds.")
    try:
        return fn(*a)
    finally:
        _lookups.release()


def _creator_rows():
    out = []
    for c in creators.all_creators():
        if profiles.needs_refresh(c):
            profiles.refresh(c["id"])
        s = live.active_for(c["id"])
        out.append({**c, "live_job": s.job["id"] if s else None, "log": creators.read_log(c["id"], 30)})
    return out


def _sync_token() -> str:
    return f"{BOOT}.{ctx.version()}.{jobs.queue_epoch() if jobs.busy_count() else 0}"


def _sync_unchanged(v: str):
    """{"v": token} if the page is up to date and this user's creators are already in memory, else None."""
    mine = creators._mem.get(ctx.uid())
    if mine is None or not v or v != _sync_token():
        return None
    for c in list(mine.values()):                      # still keep live status fresh while the page is open
        if profiles.needs_refresh(c):
            profiles.refresh(c["id"])
    return {"v": v}


@app.get("/api/sync")
def sync(v: str = ""):
    """What the page asks every couple of seconds. It sends the token it got last time; when nothing of this
    user's has changed, the answer is just that token: no files read, nothing built."""
    token = _sync_token()
    if v == token:
        return _sync_unchanged(v) or {"v": token}
    from . import notices
    return {"v": token, "jobs": [jobs.public(j) for j in jobs.list_jobs()], "creators": _creator_rows(),
            "accounts": accounts.list_accounts(), "ai": usage.brief(), "unread": notices.unread()}


@app.get("/api/jobs")
def list_jobs():
    return [jobs.public(j) for j in jobs.list_jobs()]


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    return jobs.public(_job_or_404(jid))


@app.get("/api/preview")
def link_preview(request: Request, url: str = ""):
    url = url.strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(400, "Paste a full link to a YouTube, Twitch or Kick video.")
    try:
        auth.throttle(f"preview:{_me(request).id}", 12, 60)
    except auth.AuthError:
        raise HTTPException(429, "Too many links at once. Wait a moment.")
    try:
        return _lookup(media.preview, url)
    except media.YouTubeBlocked as e:
        raise HTTPException(503, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Couldn't open that video. Check the link is public and complete.")


def _need_ai():
    """No working AI key, no clipping."""
    try:
        brain.require_ai()
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/jobs")
def create_from_link(body: dict = Body(...)):
    _need_verified()
    _quota()
    _need_ai()                                   # no working AI key, no clipping
    _throttle("newjob:" + ctx.uid(), 30, 600)
    url = str(body.get("url", "")).strip()[:500]
    if not media.site_allowed(url):
        raise HTTPException(400, "Paste a full link to a YouTube, Twitch or Kick video.")
    # even while YouTube is refusing us the video is queued: if it can't be fetched, its row offers the one-click
    # download and upload instead of an error
    creator = str(body.get("creator") or "") or None
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such streamer")
    opts = body.get("options") if isinstance(body.get("options"), dict) else {}
    allow_dup = bool(body.get("allow_duplicate")) or bool(opts.get("allow_duplicate"))
    try:
        with _create_lock:
            if not allow_dup:
                already = jobs.active_url_job(url)
                if already:
                    return {**jobs.public(already), "duplicate": True,
                            "message": "That link is already being clipped. Wait for it to finish, or resend with "
                                       "allow_duplicate to make another job on purpose."}
            _job_slots()
            job = jobs.create({"type": "url", "url": url, "name": url}, opts, creator=creator)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e) if isinstance(e, ValueError) else "Those options aren't valid.")
    seen = media._PREVIEWS.get(url)  # already looked up while the user was typing: show it straight away
    if seen:
        job.update(title=seen["title"], uploader=seen["uploader"], duration=seen["duration"])
        jobs.save(job)
        uid, jid = ctx.uid(), job["id"]

        def thumb():                 # its picture is fetched after answering, so the page gets its card at once
            with ctx.as_user(uid):
                j = jobs.get(jid)
                if j and media.save_thumb(jobs.job_dir(jid), url=url):
                    j["thumb"] = True
                    jobs.save(j)
        threading.Thread(target=thumb, daemon=True).start()
    return jobs.public(job)


def _upload_name(raw) -> tuple:
    """A safe file name for an upload, and its type. Long names (downloaders make them long) are shortened in the
    middle, never at the end, so ".mp4" survives; a name with no ending at all is taken as mp4 (the file itself is
    checked when it is opened)."""
    name = re.sub(r"[^\w.\- ]", "_", Path(str(raw or "") or "video.mp4").name) or "video.mp4"
    stem, ext = Path(name).stem, Path(name).suffix.lower()
    if not ext or not re.fullmatch(r"\.[a-z0-9]{2,4}", ext):
        stem, ext = name, ".mp4"
    return (stem[:110].rstrip(" .") or "video") + ext, ext


@app.post("/api/upload")
def create_from_file(file: UploadFile = File(...), options: str = Form("{}"), creator: str = Form("")):
    _need_verified()
    _need_ai()
    _job_slots()
    name, ext = _upload_name(file.filename)
    if ext not in VIDEO_TYPES:
        raise HTTPException(400, "Upload a video file (mp4, mov, mkv or webm).")
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such streamer")
    try:
        opts = json.loads(options)
        opts = opts if isinstance(opts, dict) else {}
    except ValueError:
        opts = {}
    updir = config.TMP_DIR / "uploads"
    updir.mkdir(exist_ok=True)
    tmp = updir / f"{os.urandom(8).hex()}{ext}"
    limit, size = config.MAX_UPLOAD_MB * 1024 * 1024, 0
    try:
        with tmp.open("wb") as f:
            while chunk := file.file.read(4 * 1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB.")
                f.write(chunk)
        try:
            with _create_lock:
                _job_slots()
                job = jobs.create({"type": "file", "path": str(tmp), "name": name}, opts, enqueue=False, creator=creator or None)
        except ValueError as e:
            raise HTTPException(400, str(e) or "Those options aren't valid.")
        except TypeError:
            raise HTTPException(400, "Those options aren't valid.")
        _disk.pop(ctx.uid(), None)
        dest = jobs.job_dir(job["id"]) / ("source" + ext)
        try:
            shutil.move(str(tmp), dest)
        except OSError as e:
            jobs.delete(job["id"])
            raise HTTPException(507 if "space" in str(e).lower() else 500, "Could not save the uploaded file to disk.")
    finally:
        tmp.unlink(missing_ok=True)
    job["source"]["path"] = str(dest)
    jobs.enqueue(job)
    return jobs.public(job)


# ---------------------------------------------------------------- big files, sent in pieces
# The page cuts a large file into pieces, sends each one, and asks for them to be joined. Each piece is small enough
# for anything standing in front of the app. Nothing is trusted from the page: the sizes are fixed when the upload
# starts, every piece must be exactly its size, and only the account that started an upload can add to it.
_UP_ID = re.compile(r"[0-9a-f]{24}")
_up_lock = threading.Lock()


def _up_root() -> Path:
    d = config.TMP_DIR / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


UP_IDLE_SEC = 15 * 60     # an upload of your own that hasn't moved for this long was left behind (tab closed, page reloaded)


def _up_active(d: Path) -> float:
    """When this upload last moved: its folder, or any piece in it (a piece being sent grows as it arrives)."""
    newest = d.stat().st_mtime
    for f in d.iterdir():
        try:
            newest = max(newest, f.stat().st_mtime)
        except OSError:
            pass
    return newest


def _up_drop(d):
    """Throw an unfinished upload away, and let go of the room it was holding."""
    from . import storage
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        storage.release(meta.get("reservation"))
    except (OSError, ValueError):
        pass
    shutil.rmtree(d, ignore_errors=True)


def _up_sweep():
    """Forget uploads that were started and never finished: anyone's after six hours, and the asker's own once
    they have stood still for UP_IDLE_SEC. An upload cut short by closing the tab or reloading the page never
    says it stopped, and it must not keep counting against the limit of uploads at once."""
    me = ctx.uid()
    for d in _up_root().glob("up-*"):
        try:
            if not d.is_dir():
                continue
            idle = time.time() - _up_active(d)
            if idle > 6 * 3600:
                _up_drop(d)
            elif idle > UP_IDLE_SEC and json.loads((d / "meta.json").read_text(encoding="utf-8")).get("user") == me:
                _up_drop(d)
        except (OSError, ValueError):
            pass


def _up_get(upid: str) -> dict:
    """The upload, only if it belongs to whoever is asking."""
    if not _UP_ID.fullmatch(upid or ""):
        raise HTTPException(404, "No such upload")
    try:
        meta = json.loads((_up_root() / f"up-{upid}" / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(404, "This upload has expired. Start it again.")
    if meta.get("user") != ctx.uid():
        raise HTTPException(404, "No such upload")
    return meta


@app.post("/api/upload/start")
def upload_start(body: dict = Body(...)):
    _need_verified()
    _job_slots()
    _quota()
    _need_ai()                                   # no working AI key, no clipping
    _throttle("upstart:" + ctx.uid(), 30, 600)
    name, ext = _upload_name(body.get("name"))
    if ext not in VIDEO_TYPES:
        raise HTTPException(400, "Upload a video file (mp4, mov, mkv or webm).")
    size = body.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise HTTPException(400, "Bad file size.")
    if size > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"That file is too big. The limit is {config.MAX_UPLOAD_MB} MB.")
    creator = str(body.get("creator") or "")
    if creator and not creators.get(creator):
        raise HTTPException(404, "No such streamer")
    opts = body.get("options") if isinstance(body.get("options"), dict) else {}
    try:
        jobs.clean_options(opts)                 # refused now rather than after the whole file has been sent
    except ValueError as e:
        raise HTTPException(400, str(e) or "Those options aren't valid.")
    except TypeError:
        raise HTTPException(400, "Those options aren't valid.")
    _up_sweep()
    # Only uploads still moving count. One that got no piece for 15 minutes was abandoned (tab closed, page reloaded,
    # browser froze before the last step): it is dropped here, or it would block new uploads for hours.
    mine = 0
    for d in _up_root().glob("up-*"):
        try:
            if json.loads((d / "meta.json").read_text(encoding="utf-8")).get("user") != ctx.uid():
                continue
            if time.time() - max(f.stat().st_mtime for f in [d, *d.iterdir()]) > 15 * 60:
                _up_drop(d)
            else:
                mine += 1
        except (OSError, ValueError):
            pass
    if mine >= config.MAX_ACTIVE_JOBS_PER_USER:
        raise HTTPException(429, f"You already have {mine} uploads in progress. Let one finish first.")
    from . import storage
    try:                                         # held room: a second upload cannot spend the same free gigabytes
        reservation = storage.reserve(ctx.uid(), size)
    except ValueError as e:
        raise HTTPException(507, str(e))
    part = config.UPLOAD_PART_MB * 1024 * 1024
    upid = os.urandom(12).hex()
    d = _up_root() / f"up-{upid}"
    try:
        d.mkdir()
        meta = {"user": ctx.uid(), "name": name, "ext": ext, "size": size, "part": part, "parts": -(-size // part),
                "options": opts, "creator": creator, "t": time.time(), "reservation": reservation}
        (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    except OSError:
        storage.release(reservation)
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(507, "There wasn't room to start this upload. Free up some space and try again.")
    return {"id": upid, "part": part, "parts": meta["parts"]}


@app.put("/api/upload/{upid}/{n}")
async def upload_part(request: Request, upid: str, n: int):
    meta = await run_in_threadpool(_up_get, upid)
    if not 0 <= n < meta["parts"]:
        raise HTTPException(400, "No such piece.")
    want = meta["part"] if n < meta["parts"] - 1 else meta["size"] - meta["part"] * (meta["parts"] - 1)
    d = _up_root() / f"up-{upid}"
    tmp = d / f"{n:05d}.{os.urandom(4).hex()}.tmp"
    got = 0
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                got += len(chunk)
                if got > want:
                    raise HTTPException(400, "That piece is the wrong size.")
                await run_in_threadpool(f.write, chunk)
        if got != want:
            raise HTTPException(400, "That piece is the wrong size.")
        tmp.replace(d / f"{n:05d}.part")           # sending a piece again simply replaces it
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "n": n}


@app.post("/api/upload/{upid}/finish")
def upload_finish(upid: str):
    meta = _up_get(upid)
    _need_verified()
    d = _up_root() / f"up-{upid}"
    with _up_lock:                                    # two "finish" calls for one upload make one video, not two
        if not (d / "meta.json").is_file():
            raise HTTPException(404, "This upload has expired. Start it again.")
        parts = [d / f"{i:05d}.part" for i in range(meta["parts"])]
        missing = [i for i, p in enumerate(parts) if not p.is_file()]
        if missing:
            raise HTTPException(409, f"Piece {missing[0] + 1} of {meta['parts']} has not arrived yet.")
        if sum(p.stat().st_size for p in parts) != meta["size"]:
            raise HTTPException(400, "The pieces do not add up to the file.")
        try:
            with _create_lock:
                _job_slots()
                job = jobs.create({"type": "file", "path": "", "name": meta["name"]}, meta["options"], enqueue=False,
                                  creator=meta["creator"] or None)
        except ValueError as e:
            raise HTTPException(400, str(e) or "Those options aren't valid.")
        except TypeError:
            raise HTTPException(400, "Those options aren't valid.")
        dest = jobs.job_dir(job["id"]) / ("source" + meta["ext"])
        try:
            with dest.open("wb") as out:
                for p in parts:
                    with p.open("rb") as src:
                        shutil.copyfileobj(src, out, 4 * 1024 * 1024)
        except OSError:
            jobs.delete(job["id"])
            storage.release(meta.get("reservation"))
            raise HTTPException(507, "There wasn't room to save this file. Delete some older videos and try again.")
        shutil.rmtree(d, ignore_errors=True)
    storage.release(meta.get("reservation"))
    _disk.pop(ctx.uid(), None)
    job["source"]["path"] = str(dest)
    jobs.enqueue(job)
    return jobs.public(job)


@app.delete("/api/upload/{upid}")
def upload_cancel(upid: str):
    meta = _up_get(upid)
    from . import storage
    storage.release(meta.get("reservation"))
    shutil.rmtree(_up_root() / f"up-{upid}", ignore_errors=True)
    _disk.pop(ctx.uid(), None)
    return {"ok": True}


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str):
    job = jobs.get(jid)
    if not job:
        raise HTTPException(404, "No such video")
    try:
        return jobs.public(jobs.cancel(job))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/jobs/{jid}/clip-anyway")
def clip_anyway(jid: str):
    """The AI found nothing clip-worthy: look again, and this time take the best moments there are. The transcript
    is reused; only the AI looks again."""
    job = jobs.get(jid)
    if not job:
        raise HTTPException(404, "No such video")
    if job.get("kind") == "live":
        raise HTTPException(400, "For live recordings, use Clip now while it is recording.")
    if job["status"] in ("queued", "running", "live"):
        raise HTTPException(400, "This video is still being worked on.")
    if any(c.get("status") == "done" for c in job.get("clips", [])):
        raise HTTPException(400, "This video already has clips.")
    if not (jobs.job_dir(jid) / "words.json").is_file():
        raise HTTPException(400, "This video has no transcript to look at again. Add it again to make clips.")
    if (job.get("source") or {}).get("type") != "url" and not jobs._source_files(job):
        raise HTTPException(400, "The original upload is no longer on our server. Upload the video again to clip it.")
    _job_slots()
    _need_ai()
    job["options"]["force"] = True
    job.update(status="queued", stage="Waiting to look again", progress=0.0, error=None)
    jobs.enqueue(job)
    creators.log(job["creator"], f"Clip anyway asked for: {job.get('title') or 'a video'}") if job.get("creator") else None
    return jobs.public(job)


@app.post("/api/jobs/{jid}/clips/{cid}/render")
def rerender(jid: str, cid: str, body: dict = Body(...)):
    job = _job_or_404(jid)
    clip = next((c for c in job["clips"] if c["id"] == cid), None)
    if not clip:
        raise HTTPException(404, "No such clip")
    if job["status"] in ("queued", "running") or clip.get("status") in ("queued", "rendering"):
        raise HTTPException(409, "This clip is still being made. Try again when it has finished.")
    _throttle("render:" + ctx.uid(), 20, 600, "That's a lot of re-makes in a short time. Wait a few minutes.")
    try:
        jobs.request_render(jid, cid, body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return jobs.public(job)


def _clip_or_404(jid: str, cid: str):
    job = _job_or_404(jid)
    clip = next((c for c in job["clips"] if c["id"] == cid), None)
    if not clip:
        raise HTTPException(404, "No such clip")
    return job, clip


@app.get("/api/layouts")
def get_layouts():
    return {"catalog": layouts.CATALOG, "aspects": list(layouts.ASPECTS.keys()), "layouts": render.LAYOUTS}


@app.get("/api/brands")
def list_caption_brands():
    p = config.DATA_DIR / "preferences"
    return {"profiles": brands.load_profiles(p), "fonts": list(brands.FONTS)}


@app.post("/api/brands")
def save_caption_brand(body: dict = Body(...)):
    _need_verified()
    name = str(body.get("name", "")).strip()
    if not 1 <= len(name) <= 60:
        raise HTTPException(400, "Use a profile name of 1–60 characters.")
    p = config.DATA_DIR / "preferences"
    try:
        saved = brands.save_profile(p, name, body.get("settings", {}))
        return saved
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/branding")
def get_branding(scope: str = "default", key: str = "", campaign_key: str = "", creator_id: str = ""):
    """Saved branding profiles, plain text ideas and style choices. Changes nothing."""
    _throttle("branding:" + ctx.uid(), 60, 60)
    try:
        return branding.info(scope=scope, key=key, campaign_key=campaign_key, creator_id=creator_id)
    except LookupError:
        raise HTTPException(404, "That campaign, streamer or account is not saved here.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load branding just now: " + safe.friendly(e, 200))


@app.put("/api/branding")
def save_branding(body: dict = Body(...)):
    """Save the owner's branding profile for the default, one campaign, one streamer or one account."""
    _need_verified()
    _throttle("brandingsave:" + ctx.uid(), 30, 60)
    try:
        profile = branding.save_profile(scope=body.get("scope") or "default", key=body.get("key") or "", data=body)
        return {**branding.info(scope=profile["scope"], key=profile["key"]), "saved": profile["id"]}
    except LookupError:
        raise HTTPException(404, "That campaign, streamer or account is not saved here.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't save branding just now: " + safe.friendly(e, 200))


@app.delete("/api/branding")
def clear_branding(scope: str = "default", key: str = ""):
    """Remove one saved branding profile."""
    _need_verified()
    _throttle("brandingclear:" + ctx.uid(), 30, 60)
    try:
        profile = branding.clear_profile(scope=scope, key=key)
        return {"ok": True, "profile": profile, "profiles": branding.all_profiles()}
    except LookupError:
        raise HTTPException(404, "There is no saved branding profile for that target.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't clear branding just now: " + safe.friendly(e, 200))


@app.get("/api/brand-kits")
def list_brand_kits(campaign_key: str = ""):
    """Campaign brand kits already made, and what each platform can do to a profile. Changes nothing."""
    _throttle("brandkits:" + ctx.uid(), 60, 60)
    try:
        return {"kits": brand_kits.list_kits(campaign_key=campaign_key),
                "capabilities": brand_kits.profile_capabilities()}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load brand kits just now: " + safe.friendly(e, 200))


@app.post("/api/brand-kits")
def create_brand_kit(body: dict = Body(...)):
    """Draft and validate a brand kit for a campaign from its exact rules, a guide and owner input."""
    _need_verified()
    _throttle("brandkitnew:" + ctx.uid(), 20, 60)
    body = body or {}
    try:
        kit = brand_kits.create(campaign_key=str(body.get("campaign_key") or ""),
                                account_id=str(body.get("account_id") or ""),
                                brand_guide_text=str(body.get("brand_guide_text") or ""),
                                owner_input=body.get("owner_input") if isinstance(body.get("owner_input"), dict) else {},
                                platform=str(body.get("platform") or ""))
        return {"kit": brand_kits.preview(kit)}
    except LookupError:
        raise HTTPException(404, "That campaign or account is not saved here.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't make a brand kit just now: " + safe.friendly(e, 200))


@app.get("/api/brand-kits/{kid}")
def get_brand_kit(kid: str):
    """One brand kit with its validation, provenance and manual steps. Changes nothing."""
    _throttle("brandkit:" + ctx.uid(), 80, 60)
    try:
        return {"kit": brand_kits.preview(brand_kits.get(kid))}
    except LookupError:
        raise HTTPException(404, "No such brand kit.")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load that brand kit just now: " + safe.friendly(e, 200))


@app.post("/api/brand-kits/{kid}/edit")
def edit_brand_kit(kid: str, body: dict = Body(...)):
    """Owner edits the generated fields. The kit returns to review and any old approval is cleared."""
    _need_verified()
    body = body or {}
    changes = body.get("changes") if isinstance(body.get("changes"), dict) else {
        k: v for k, v in body.items() if k not in ("note", "changes")}
    try:
        return {"kit": brand_kits.edit(kid, changes, note=str(body.get("note") or ""))}
    except LookupError:
        raise HTTPException(404, "No such brand kit or account.")
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't edit that brand kit just now: " + safe.friendly(e, 200))


@app.post("/api/brand-kits/{kid}/reject")
def reject_brand_kit(kid: str, body: dict = Body(None)):
    """Owner rejects this kit version. Editing it later makes a fresh needs_review version."""
    _need_verified()
    try:
        return {"kit": brand_kits.reject(kid, note=str((body or {}).get("note") or ""))}
    except LookupError:
        raise HTTPException(404, "No such brand kit.")
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't reject that brand kit just now: " + safe.friendly(e, 200))


@app.get("/api/brand-kits/{kid}/asset/{name}")
def brand_kit_asset(kid: str, name: str):
    """A generated preview image for one brand kit. Only the owner's session reaches this route."""
    _throttle("brandkitasset:" + ctx.uid(), 120, 60)
    try:
        path = brand_kits.asset_path(kid, name)
    except LookupError:
        raise HTTPException(404, "No such brand-kit preview image.")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load that preview image: " + safe.friendly(e, 200))
    media = "image/svg+xml" if path.suffix.lower() == ".svg" else "image/png"
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, no-cache"})


@app.post("/api/brand-kits/{kid}/approve")
def approve_brand_kit(kid: str, body: dict = Body(None)):
    """Owner approval of this exact kit hash and campaign rule version. Only the owner's session reaches it."""
    _need_verified()
    try:
        return {"kit": brand_kits.approve(kid, note=str((body or {}).get("note") or ""))}
    except LookupError:
        raise HTTPException(404, "No such brand kit.")
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't approve that brand kit just now: " + safe.friendly(e, 200))


@app.post("/api/brand-kits/{kid}/apply")
def apply_brand_kit(kid: str, body: dict = Body(None)):
    """After owner approval: pass the look to the clipper and return manual profile steps. No social API is called."""
    _need_verified()
    try:
        return {"kit": brand_kits.apply(kid, note=str((body or {}).get("note") or ""),
                                        account_id=str((body or {}).get("account_id") or ""))}
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except LookupError:
        raise HTTPException(404, "No such brand kit or account.")
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't apply that brand kit just now: " + safe.friendly(e, 200))


@app.post("/api/brand-kits/{kid}/profile-update/preview")
def preview_brand_kit_profile_update(kid: str, body: dict = Body(None)):
    """Show current and proposed YouTube profile fields, source, campaign rule version and OAuth state. No write."""
    _need_verified()
    _throttle("profileupdateprev:" + ctx.uid(), 30, 60)
    body = body or {}
    try:
        return {"kit": profile_updates.dry_run(kid, account_id=str(body.get("account_id") or ""))}
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except LookupError:
        raise HTTPException(404, "No such brand kit or account.")
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't preview that profile update just now: " + safe.friendly(e, 200))


@app.post("/api/brand-kits/{kid}/profile-update/apply")
def apply_brand_kit_profile_update(kid: str, body: dict = Body(None)):
    """Apply only the exact owner-approved YouTube fields after a fresh preview. Verified fields become applied."""
    _need_verified()
    _throttle("profileupdateapply:" + ctx.uid(), 10, 60)
    body = body or {}
    fields = body.get("approved_fields")
    if fields is None:
        fields = body.get("fields")
    try:
        return {"kit": profile_updates.apply(kid, fields if fields is not None else [],
                                             str(body.get("preview_hash") or ""),
                                             account_id=str(body.get("account_id") or ""))}
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except LookupError:
        raise HTTPException(404, "No such brand kit or account.")
    except ValueError as e:
        raise HTTPException(409, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't update that profile just now: " + safe.friendly(e, 200))


@app.get("/api/branding/check")
def check_branding(job_id: str = ""):
    """Compare a video's clips with the saved branding profile for its campaign, streamer or account."""
    _throttle("brandingcheck:" + ctx.uid(), 60, 60)
    try:
        return branding.check(job_id=job_id)
    except LookupError:
        raise HTTPException(404, "That video is not saved here.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't check branding just now: " + safe.friendly(e, 200))


@app.get("/api/jobs/{jid}/clips/{cid}/subtitles")
def export_clip_subtitles(jid: str, cid: str, format: str = "srt"):
    job, clip = _clip_or_404(jid, cid)
    if format not in ("srt", "vtt"):
        raise HTTPException(400, "Format must be srt or vtt")
    try:
        words_path = Path(job["dir"]) / "words.json"
        if not words_path.is_file():
            raise HTTPException(404, "Transcript not found")
        words = json.loads(words_path.read_text(encoding="utf-8"))
        clip_words = [w for w in words if clip["start"] <= w.get("s", w.get("start", 0)) < clip["end"]]
        rel_words = [dict(w, s=w.get("s", 0) - clip["start"], e=w.get("e", 0) - clip["start"]) for w in clip_words]
        track = subtitles.write_track(rel_words, format=format, duration=clip["end"] - clip["start"])
        media_type = "text/vtt" if format == "vtt" else "application/x-subrip"
        return Response(content=track, media_type=media_type, headers={
            "Content-Disposition": f'attachment; filename="clip-{cid}.{format}"'
        })
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"Subtitle export failed: {e}")


@app.post("/api/jobs/{jid}/clips/{cid}/subtitles")
def import_clip_subtitles(jid: str, cid: str, body: dict = Body(...)):
    job, clip = _clip_or_404(jid, cid)
    text = str(body.get("text", "")).strip()
    if not text:
        raise HTTPException(400, "Provide subtitle text in SRT or WebVTT format.")
    try:
        cues = subtitles.parse_track(text)
        new_rel_words = subtitles.cues_to_words(cues)
        new_abs_words = [dict(w, s=w["s"] + clip["start"], e=w["e"] + clip["start"]) for w in new_rel_words]
        words_path = Path(job["dir"]) / "words.json"
        existing = json.loads(words_path.read_text(encoding="utf-8")) if words_path.is_file() else []
        filtered = [w for w in existing if not (clip["start"] <= w.get("s", 0) < clip["end"])]
        merged = sorted(filtered + new_abs_words, key=lambda w: w["s"])
        words_path.write_text(json.dumps(merged), encoding="utf-8")
        jobs.request_render(jid, cid, {})
        ctx.bump()
        return {"ok": True, "words": len(new_abs_words)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/facecam/detect")
def detect_facecam_box(body: dict = Body(...)):
    jid = body.get("job_id")
    if not jid:
        raise HTTPException(400, "job_id is required.")
    job = _job_or_404(jid)
    src_path = job.get("source_path") or (job.get("source") or {}).get("path")
    if not src_path or not Path(src_path).is_file():
        raise HTTPException(400, "Source video file is not available on disk.")
    return facecam_detect.detect_facecam(Path(src_path))


@app.put("/api/jobs/{jid}/clips/{cid}/text")
def clip_text(jid: str, cid: str, body: dict = Body(...)):
    """Save a clip's title, description and hashtags. The video is not made again."""
    job, clip = _clip_or_404(jid, cid)
    _throttle("cliptext:" + ctx.uid(), 120, 600)
    try:
        jobs.save_post_text(job, clip, body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return jobs.public(job)


@app.post("/api/jobs/{jid}/clips/{cid}/write")
def clip_write(jid: str, cid: str):
    """Ask the AI for a new title, description and hashtags for one clip. Returned to the page, not saved."""
    job, clip = _clip_or_404(jid, cid)
    _throttle("clipwrite:" + ctx.uid(), 20, 600, "That's a lot of rewrites in a short time. Wait a few minutes.")
    usage.set_context(job.get("creator"), job.get("title") or "")
    try:
        return brain.post_text(jobs.spoken_in(job, clip), job.get("title") or "", job.get("uploader") or "",
                               game=job.get("game") or None)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(503, str(e))


@app.patch("/api/jobs/{jid}/clips/{cid}")
def edit_clip_text(jid: str, cid: str, body: dict = Body(...)):
    job = _job_or_404(jid)
    if not any(c["id"] == cid for c in job["clips"]):
        raise HTTPException(404, "No such clip")
    jobs.update_text(jid, cid, body)
    return jobs.public(job)


@app.post("/api/jobs/{jid}/clips/{cid}/copy")
def copy_clip(jid: str, cid: str, body: dict = Body(...)):
    job = _job_or_404(jid)
    clip = next((c for c in job["clips"] if c["id"] == cid), None)
    if not clip:
        raise HTTPException(404, "No such clip")
    if job["status"] in ("queued", "running") or clip.get("status") in ("queued", "rendering"):
        raise HTTPException(409, "This clip is still being made. Try again when it has finished.")
    _throttle("render:" + ctx.uid(), 20, 600, "That's a lot of re-makes in a short time. Wait a few minutes.")
    try:
        new = jobs.copy_clip(jid, cid, body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return {"job": jobs.public(job), "clip": new}


@app.post("/api/jobs/{jid}/stop")
def stop_job(jid: str):
    job = _job_or_404(jid)
    if not jobs.stop(jid):
        raise HTTPException(409, "This video isn't being worked on, so there is nothing to stop.")
    return jobs.public(job)


@app.post("/api/jobs/{jid}/retry")
def retry_job(jid: str):
    job = _job_or_404(jid)
    _throttle("retry:" + ctx.uid(), 20, 600, "That's a lot of retries in a short time. Wait a few minutes.")
    if not jobs.retry(jid):
        raise HTTPException(409, "Only a video that stopped or failed can be started again.")
    return jobs.public(job)


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str, keep_clips: int = 0):
    job = _job_or_404(jid)
    if job["status"] in ("queued", "running", "live") or jid in live.SESSIONS:
        raise HTTPException(409, "This is still being worked on. Stop it or wait for it to finish first.")
    if keep_clips:
        account.drop_video(jid)              # the video goes, the clips made from it stay
    else:
        jobs.delete(jid)
    return {"ok": True, "kept": bool(keep_clips)}


def _pairs(v, limit=300) -> list:
    """[[video id, clip id], ...] from the page, checked."""
    out = []
    for x in (v if isinstance(v, list) else [])[:limit]:
        if isinstance(x, (list, tuple)) and len(x) == 2 and all(isinstance(y, str) and re.fullmatch(r"[\w\-]{1,60}", y) for y in x):
            out.append((x[0], x[1]))
    return out


@app.delete("/api/jobs/{jid}/clips/{cid}")
def delete_clip(jid: str, cid: str):
    _job_or_404(jid)
    try:
        if not account.delete_clip(jid, cid):
            raise HTTPException(404, "No such clip")
    except account.Busy as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/api/bulk/delete")
def bulk_delete(body: dict = Body(...)):
    _throttle("bulkdel:" + ctx.uid(), 30, 600)
    vids = [x for x in (body.get("videos") if isinstance(body.get("videos"), list) else [])[:300]
            if isinstance(x, str) and re.fullmatch(r"[\w\-]{8,60}", x)]
    return account.delete_many(vids, _pairs(body.get("clips")), keep_clips=bool(body.get("keep_clips")))


@app.get("/api/clips.zip")
def clips_zip(ids: str = ""):
    """Many clips as one download. `ids` is video.clip pairs separated by commas."""
    _throttle("zip:" + ctx.uid(), 12, 600, "Give it a moment: you just downloaded several groups of clips.")
    pairs = _pairs([p.split(".", 1) for p in ids.split(",") if "." in p][:300])
    try:
        f = account.zip_clips(pairs)
    except ValueError as e:
        raise HTTPException(400, str(e))
    from starlette.background import BackgroundTask
    return FileResponse(f, filename=f"cutit-clips-{len(pairs)}.zip", media_type="application/zip",
                        headers={"Cache-Control": "private, no-store"}, background=BackgroundTask(lambda: f.unlink(missing_ok=True)))


@app.delete("/api/creators/{cid}")
def delete_creator(cid: str, keep_videos: int = 0):
    _throttle("cdel:" + ctx.uid(), 30, 600)
    try:
        r = account.delete_creator(cid, keep_videos=bool(keep_videos))
    except account.Busy as e:
        raise HTTPException(409, str(e))
    if not r.get("ok"):
        raise HTTPException(404, "No such streamer")
    return r


@app.post("/api/account/delete")
def delete_my_account(request: Request, body: dict = Body(...)):
    """Deletes the signed-in account and everything in it. The page asks for the email to be typed, so it cannot
    happen by a stray click or a request the person did not mean to make."""
    me_ = _me(request)
    if str(body.get("confirm") or "").strip().lower() != me_.email.lower():
        raise HTTPException(400, "Type your email address exactly to confirm.")
    try:
        account.delete_account(me_.id)
    except account.Busy as e:
        raise HTTPException(409, str(e))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.cookie_args("x")["key"], path="/")
    return resp


@app.get("/media/{jid}/{name}")
def media_file(jid: str, name: str, download: int = 0):
    if not re.fullmatch(r"[\w\-]+\.(mp4|jpg)", name):
        raise HTTPException(404)
    job = _job_or_404(jid)
    f = Path(job["dir"]) / "clips" / name
    if not f.is_file():
        raise HTTPException(404)
    save_as = name
    if download and name.endswith(".mp4"):
        # a clip is saved under its title, not "clip01.mp4", the same as when several are downloaded as a zip
        clip = next((c for c in job.get("clips", []) if Path(str(c.get("file") or "")).name == name), None)
        if clip:
            save_as = account.clip_title_name(clip, Path(name).stem) + ".mp4"
    return FileResponse(f, filename=save_as if download else None, headers={"Cache-Control": "private, max-age=300"})


# ================================================================ creators and live recording
def _channel_ok(body: dict):
    links = [str(body.get("channel") or "").strip()]
    chs = body.get("channels")
    if chs is not None and not isinstance(chs, dict):
        raise HTTPException(400, "Bad channel list.")
    for plat, url in (chs or {}).items():
        url = str(url or "").strip()
        if url and creators.platform_key(url) != plat:
            raise HTTPException(400, f"That link isn't a {plat.title()} channel.")
        links.append(url)
    for ch in links:
        if ch and not media.site_allowed(live.normalize(ch)):
            raise HTTPException(400, "Channel links must be from YouTube, Twitch or Kick.")


@app.get("/api/admin/email-preview")
def email_preview(request: Request, kind: str = "verify"):
    """What account emails look like, for admins."""
    from . import mailer
    _admin(request)
    if kind == "reset":
        page = mailer.preview("Reset your password", "Someone asked to reset the password for this Cut it by Ai With Atif account. If that was you, choose a new one below.",
                              "Choose a new password", config.PUBLIC_URL + "/reset?t=example",
                              "The link works for one hour. If you didn't ask for this, ignore this email and your password stays the same.")
    else:
        page = mailer.preview()
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@app.post("/api/admin/test-email")
def test_email(request: Request):
    """Send the confirm-email template to the admin, to check the email service works."""
    from . import mailer
    me_ = _admin(request)
    if not mailer.ready():
        raise HTTPException(400, "No email service is set up yet. Add the PEAKCUT_SMTP settings to .env first.")
    mailer.send(me_.email, "Cut it by Ai With Atif test email", "Your emails are working",
                "This is a test from your Cut it by Ai With Atif server. Account emails like this one will now reach people.",
                "Open Cut it by Ai With Atif", config.PUBLIC_URL + "/app", "You can ignore this message.")
    return {"sent_to": me_.email}


@app.post("/api/feedback")
def send_feedback(request: Request, body: dict = Body(...)):
    from . import feedback
    u = _me(request)
    try:
        auth.throttle("feedback:" + u.id, 10, 3600)
        return feedback.submit(u.id, str(body.get("kind", "")), str(body.get("message", "")),
                               str(body.get("page", "")), str(body.get("context", "")))
    except auth.AuthError:
        raise HTTPException(429, "You've sent a lot of messages in the last hour. Try again a bit later.")
    except feedback.Refused as e:
        raise HTTPException(400, str(e))


@app.get("/api/admin/feedback")
def admin_feedback(request: Request, status: str = ""):
    from . import feedback
    _admin(request)
    return feedback.listing(status)


@app.post("/api/admin/feedback/seen")
def admin_feedback_seen(request: Request, body: dict = Body(...)):
    """The admin has these messages on screen, so they stop counting as new."""
    from . import feedback
    _admin(request)
    try:
        return {"seen": feedback.mark_seen(body.get("ids"))}
    except feedback.Refused as e:
        raise HTTPException(400, str(e))


@app.post("/api/admin/feedback/remove")
def admin_feedback_remove(request: Request, body: dict = Body(...)):
    from . import feedback
    me_ = _admin(request)
    try:
        return {"removed": feedback.remove(body.get("ids"), me_.id)}
    except feedback.Refused as e:
        raise HTTPException(400, str(e))


@app.post("/api/admin/feedback/{fid}")
def admin_feedback_status(request: Request, fid: int, body: dict = Body(...)):
    from . import feedback
    _admin(request)
    try:
        feedback.set_status(fid, str(body.get("status", "")))
    except feedback.Refused as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/notifications")
def notifications_list():
    from . import notices
    return notices.mine()


@app.post("/api/notifications/read")
def notifications_read():
    from . import notices
    notices.read_all()
    return {"ok": True}


@app.get("/api/me/photo")
def my_photo(request: Request):
    u = _me(request)
    got = auth.photo(u.id) if u else None
    if not got:
        raise HTTPException(404)
    return FileResponse(got[0], media_type=got[1], headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/channel-preview")
def channel_preview(request: Request, url: str = ""):
    url = url.strip()[:300]
    if not url or not media.site_allowed(live.normalize(url)):
        raise HTTPException(400, "Paste a YouTube, Twitch or Kick channel link.")
    try:
        auth.throttle(f"chanprev:{_me(request).id}", 12, 60)
    except auth.AuthError:
        raise HTTPException(429, "Too many lookups at once. Wait a moment.")
    try:
        return _lookup(profiles.preview, url)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Couldn't open that channel. Check the link.")


# ================================================================ Live now: find a streamer, clip them 24/7
@app.get("/api/discover/img")
def discover_img(u: str = "", w: int = 160):
    """Streamers' and campaigns' pictures, fetched from the platforms' own image servers only (discover.IMG_HOSTS)."""
    try:
        got = discover.image(u[:600], w)
    except Exception:  # noqa: BLE001
        got = None
    if not got:
        raise HTTPException(404)
    return Response(got[0], media_type=got[1], headers={"Cache-Control": "private, max-age=" + ("240" if "previews-ttv" in u else "3600")})


@app.get("/api/discover/live")
def discover_live(lang: str = "en", kind: str = "gaming"):
    _throttle("disc:" + ctx.uid(), 40, 60)
    try:
        return {"streams": discover.top_live(lang, kind), "langs": discover.LANGS}
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Couldn't reach Twitch just now. Try again in a minute.")


@app.get("/api/discover/gta")
def discover_gta():
    _throttle("disc:" + ctx.uid(), 40, 60)
    try:
        return {"streams": discover.game_live()}
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Couldn't reach Twitch just now. Try again in a minute.")


@app.get("/api/discover/famous")
def discover_famous():
    _throttle("disc:" + ctx.uid(), 40, 60)
    try:
        return {"streamers": discover.famous(), "groups": discover.GROUPS, "max_live": config.MAX_LIVE_PER_USER}
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load the streamers just now. Try again in a minute.")


@app.get("/api/discover/search")
def discover_search(q: str = ""):
    _throttle("dsearch:" + ctx.uid(), 30, 60, "Searching too fast. Wait a moment.")
    try:
        return {"results": _lookup(discover.search, q)}
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Search isn't working just now. Try again in a minute.")


@app.get("/api/campaigns")
def campaign_list():
    """Clipping campaigns to earn from (read from Content Rewards' public page, refreshed in the background)."""
    _throttle("camp:" + ctx.uid(), 30, 60)
    try:
        rows = campaigns.listing()
    except Exception:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load the campaigns just now. Try again in a few minutes.")
    st = campaigns.status()
    return {"campaigns": rows, "source": campaigns.SOURCE,
            "last_checked": st["last_checked_text"], "checked_ok": st["ok"], "check_error": st["error"]}


@app.post("/api/campaigns/refresh")
def campaign_refresh():
    """Check Content Rewards now. The background loop also checks every 30 minutes."""
    _throttle("campref:" + ctx.uid(), 6, 60)
    try:
        st = campaigns.refresh()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't check the campaign list just now: " + safe.friendly(e, 200))
    if not st.get("ok"):
        raise HTTPException(503, "Couldn't check the campaign list just now: " + (st.get("error") or "the page didn't answer."))
    return st


@app.get("/api/campaigns/intelligence")
def campaign_intelligence(top: int = 5, platform: str = "", min_score: str = "", max_effort: str = "",
                          no_application: bool = False, source: str = "", deep: bool = False):
    """The owner's view of Campaign Intelligence V2: ranked picks with budget/competition warnings and changes."""
    from . import campaign_intel
    _throttle("campint:" + ctx.uid(), 20, 60)
    try:
        return campaign_intel.strategy(top=top, deep=deep, platform=platform, min_score=min_score,
                                       max_effort=max_effort, no_application=no_application, source=source)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't work out the campaign plan just now: " + safe.friendly(e, 200))


@app.get("/api/sources/discover")
def sources_discover(campaign_key: str = "", limit: int = 20, campaigns_limit: int = 5, inspect: bool = False,
                     inspect_limit: int = 10):
    """Candidate source videos and channels for saved campaigns, with a rights guard and duplicate check.

    With inspect=1 it also opens up to a few public video links for their title, length and availability.
    """
    from . import source_discovery
    _throttle("srcdiscover:" + ctx.uid(), 20, 60)
    if inspect:
        _throttle("srcinspect:" + ctx.uid(), 6, 60)
    try:
        if inspect:
            return source_discovery.discover(campaign_key=campaign_key, limit=limit, campaigns_limit=campaigns_limit,
                                             inspect=True, inspect_limit=inspect_limit)
        return source_discovery.discover(campaign_key=campaign_key, limit=limit, campaigns_limit=campaigns_limit)
    except LookupError:
        raise HTTPException(404, "That campaign is not saved here. Evaluate it first, or open My campaigns.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't look for source videos just now: " + safe.friendly(e, 200))


@app.post("/api/sources/check")
def sources_check(body: dict = Body(...)):
    """Read one public video link page for its title, length and availability. Nothing is downloaded or posted."""
    _need_verified()
    _throttle("srccheck:" + ctx.uid(), 20, 60)
    url = str((body or {}).get("url") or "").strip()
    try:
        from . import source_discovery
        return source_discovery.check_url(url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't check that link just now: " + safe.friendly(e, 200))


@app.post("/api/sources/rights")
def sources_rights_confirm(body: dict = Body(...)):
    """Owner records that reuse rights for one linked source are confirmed, with a written reference."""
    _need_verified()
    _throttle("srcrights:" + ctx.uid(), 20, 60)
    body = body or {}
    try:
        from . import source_discovery
        return {"rights": source_discovery.confirm_rights(
            campaign_key=str(body.get("campaign_key") or ""), url=str(body.get("url") or ""),
            reference=str(body.get("reference") or ""), note=str(body.get("note") or ""))}
    except LookupError:
        raise HTTPException(404, "That campaign is not saved here. Evaluate it first, or open My campaigns.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't save the rights confirmation just now: " + safe.friendly(e, 200))


@app.get("/api/sources/rights")
def sources_rights_list(campaign_key: str = ""):
    """Owner view of saved reuse-rights confirmations, with their written references."""
    from . import source_discovery
    return source_discovery.rights_records(campaign_key=campaign_key)


@app.get("/api/campaigns/{camp}")
def campaign_one(camp: str):
    """One campaign's brief: the full description, pay on each platform, and how much more there is after joining."""
    _throttle("camp1:" + ctx.uid(), 60, 60)
    try:
        return campaigns.detail(camp)
    except LookupError:
        raise HTTPException(404, "That campaign isn't listed any more.")
    except Exception:
        raise HTTPException(503, "Couldn't load that campaign just now. Try again in a few minutes.")


def _campaign_done(cid: str, c: dict, e: dict, added: list, what: str) -> dict:
    if cid:
        creators.log(cid, f"{what}: {e['name']}")
    for x in creators.all_creators():          # running recordings follow from their next clip on
        if x.get("campaign_use") == e["key"] or x["id"] == cid:
            live.follow_campaign(x)
    return {"creator": c, "campaign": e, "tags": added, "campaigns": creators.lib_all()}


def _campaign_or_404(cid: str, key: str):
    c = creators.get(cid) if cid else None
    e = creators.campaign(c, key)
    if not e:
        raise HTTPException(404, "That campaign isn't in your campaigns any more.")
    return c, e


# ---- My campaigns: set up once, used by any streamer, video or recording
def _usage() -> dict:
    out = {}
    for e in creators.lib_all():
        out[e["key"]] = {"streamers": [], "videos": 0, "clips": 0, "posted": 0, "planned": 0}
    for c in creators.all_creators():
        for k in c.get("campaign_keys", []):
            if k in out:
                out[k]["streamers"].append({"id": c["id"], "name": c["name"], "use": c.get("campaign_use") == k})
    for j in jobs.list_jobs():
        u = out.get(j.get("campaign") or "")
        if not u:
            continue
        u["videos"] += 1
        for cl in j.get("clips", []):
            if cl.get("status") != "done":
                continue
            u["clips"] += 1
            st = [p.get("status") for p in (cl.get("posts") or {}).values()]
            u["posted"] += "posted" in st
            u["planned"] += any(x in ("scheduled", "posting") for x in st)
    return out


@app.get("/api/templates")
def list_templates():
    return templates.all_templates()


def _tpl_err(fn, *a):
    try:
        return fn(*a)
    except KeyError:
        raise HTTPException(404, "That style isn't there any more.")
    except ValueError as er:
        raise HTTPException(400, str(er))


@app.post("/api/templates")
def add_template(body: dict = Body(...)):
    _throttle("tpl:" + ctx.uid(), 60, 600)
    t = _tpl_err(templates.add, body)
    return {**templates.all_templates(), "saved": t["id"]}


def _restyle():
    """A style changed: running recordings make their next clips with it straight away, and clips still waiting
    to be made in any video take it too."""
    for c in creators.all_creators():
        if live.active_for(c["id"]):
            live.follow_campaign(creators.get(c["id"]))
    jobs.restyle()


@app.put("/api/templates/{tid}")
def edit_template(tid: str, body: dict = Body(...)):
    _throttle("tpl:" + ctx.uid(), 120, 600)
    _tpl_err(templates.edit, tid, body)
    _restyle()
    return {**templates.all_templates(), "saved": tid}


@app.delete("/api/templates/{tid}")
def drop_template(tid: str):
    _tpl_err(templates.drop, tid)
    for c in creators.all_creators():          # streamers that used it go back to the default template
        if c.get("template") == tid:
            creators.update(c["id"], {"template": ""})
    _restyle()
    return templates.all_templates()


@app.post("/api/templates/{tid}/default")
def default_template(tid: str):
    _tpl_err(templates.set_default, tid)
    _restyle()
    return templates.all_templates()


@app.get("/api/templates/sample.{ext}")
def style_sample(ext: str):
    """The ten seconds of video (its first picture, and a blurred one) that style previews play."""
    if ext not in ("mp4", "jpg", "blur.jpg"):
        raise HTTPException(404)
    try:
        mp4, jpg = templates.sample()
        if ext == "jpg":
            templates.sample_cam()
    except Exception:  # noqa: BLE001
        raise HTTPException(404, "No sample yet")
    f = mp4 if ext == "mp4" else jpg if ext == "jpg" else jpg.with_name("style-sample-blur.jpg")
    return FileResponse(f, media_type="video/mp4" if ext == "mp4" else "image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/templates/sample/cam")
def style_sample_cam():
    """Find the streamer's cam in the preview video again, now (to try the AI on it)."""
    _throttle("tplcam:" + ctx.uid(), 20, 600)
    try:
        templates.sample()
        (config.user_dir(ctx.uid()) / "style-sample-cam.json").unlink(missing_ok=True)
        cam = templates.sample_cam()
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "Couldn't read your preview video. Pick another one in Preview video.")
    return {**templates.all_templates(), "found": bool(cam)}


@app.get("/api/templates/videos")
def style_videos():
    """Your videos and recordings that style previews can play."""
    return {"videos": templates.sample_videos()}


@app.get("/api/templates/videos/{jid}/thumb.jpg")
def style_video_thumb(jid: str):
    f = templates.video_thumb(jid)
    if not f:
        raise HTTPException(404)
    return FileResponse(f, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/templates/videos/{jid}")
def style_video_pick(jid: str):
    """Style previews play this video from now on."""
    _throttle("tplvid:" + ctx.uid(), 20, 600)
    try:
        cam = templates.pick_sample(jid)
    except KeyError as e:
        raise HTTPException(404, str(e.args[0]))
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "Couldn't read that video. Try another one.")
    return {**templates.all_templates()}


def _creator_or_404(cid):
    try:
        c = creators.get(cid)
    except ValueError:
        c = None
    if not c:
        raise HTTPException(404, "No such streamer")
    return c


@app.get("/api/creators/{cid}/cam-frame.jpg")
def creator_cam_frame(cid: str):
    """A recent picture of the streamer's stream, to see and set where their cam is."""
    c = _creator_or_404(cid)
    srcs = jobs.sources_of(c["id"], 3)
    if not srcs:
        raise HTTPException(404, "No video of this streamer yet.")
    out = creators.root(c["id"]) / "cam-frame.jpg"
    if not out.is_file() or time.time() - out.stat().st_mtime > 6 * 3600:
        try:
            media.run(["ffmpeg", "-y", "-v", "error", "-ss", "2", "-i", srcs[0], "-frames:v", "1", "-vf", "scale=1280:720", "-q:v", "4", str(out)], timeout=60)
        except Exception:  # noqa: BLE001
            raise HTTPException(404, "Couldn't read a picture from this streamer's video.")
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/creators/{cid}/cam/find")
def creator_cam_find(cid: str):
    """Look for the streamer's cam in their newest videos again."""
    from . import facecam
    c = _creator_or_404(cid)
    _throttle("camfind:" + ctx.uid(), 20, 600)
    srcs = jobs.sources_of(c["id"], 6)
    if not srcs:
        raise HTTPException(400, "Clip a video or a live stream of this streamer first, then their cam can be found.")
    box = facecam.find(srcs, 12)
    c = creators.update(c["id"], {"cam": box, "cam_auto": bool(box), "cam_none": not box})
    return {"creator": c, "found": bool(box)}


@app.get("/fonts/{name}")
def caption_font(name: str):
    """The caption fonts, so the template preview draws with the same letters as the clips."""
    if name not in templates.FONTS.values():
        raise HTTPException(404, "No such font")
    return FileResponse(Path(render.__file__).resolve().parent / "fonts" / name, media_type="font/ttf",
                        headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/my-campaigns")
def my_campaigns():
    return {"campaigns": creators.lib_all(), "usage": _usage()}


@app.post("/api/my-campaigns")
def my_campaign_add(body: dict = Body(...)):
    """A campaign joins My campaigns: a listed one by "id" (its name, link, pay and brief filled in), or one set up
    by hand. It waits to be set up (logo, hashtags) before anything uses it."""
    _throttle("ccamp:" + ctx.uid(), 60, 600)
    entry = _listed_or_hand(body)
    try:
        e, tags = creators.lib_add(entry)
    except ValueError as er:
        raise HTTPException(400, str(er))
    return _campaign_done("", None, e, tags, "Campaign added")


@app.put("/api/my-campaigns/{key}")
def my_campaign_edit(key: str, body: dict = Body(...)):
    _throttle("ccamp:" + ctx.uid(), 60, 600)
    try:
        e, added = creators.lib_edit(key, body)
    except KeyError:
        raise HTTPException(404, "That campaign isn't in your campaigns any more.")
    except ValueError as er:
        raise HTTPException(400, str(er))
    return _campaign_done("", None, e, added, "Campaign changed")


@app.get("/api/my-campaigns/{key}/rules")
def my_campaign_rules_get(key: str):
    """Owner view of this campaign's versioned rules: values, status, required flags and sources."""
    try:
        return campaign_rules.summary(key)
    except Exception:
        raise HTTPException(404, "That campaign isn't in your campaigns any more.")


@app.put("/api/my-campaigns/{key}/rules")
def my_campaign_rules_save(key: str, body: dict = Body(...)):
    """Save rules by hand or from pasted document text. A new version marks waiting posts stale."""
    _throttle("ccamp:" + ctx.uid(), 60, 600)
    try:
        return campaign_rules.save(key, body)
    except LookupError:
        raise HTTPException(404, "That campaign isn't in your campaigns any more.")
    except ValueError as er:
        raise HTTPException(400, str(er))


@app.post("/api/my-campaigns/{key}/rules/file")
def my_campaign_rules_file(key: str, body: dict = Body(...)):
    """Read an uploaded rules file (PDF, TXT, Markdown or CSV) and save its text as a new rules version."""
    _need_verified()
    _throttle("ccamp:" + ctx.uid(), 20, 600)
    body = body or {}
    try:
        got = campaign_rules.extract_upload(str(body.get("filename") or ""),
                                            str(body.get("content_base64") or body.get("data") or ""))
        saved = campaign_rules.save(key, {"document_text": got["text"], "document": got})
        return {"rules": saved, "document": saved.get("document") or {}}
    except LookupError:
        raise HTTPException(404, "That campaign isn't in your campaigns any more.")
    except ValueError as er:
        raise HTTPException(400, str(er))


@app.delete("/api/my-campaigns/{key}")
def my_campaign_drop(key: str):
    try:
        e = creators.lib_drop(key)
    except KeyError:
        raise HTTPException(404, "That campaign isn't in your campaigns any more.")
    return {"campaign": e, "campaigns": creators.lib_all()}


def _listed_or_hand(body: dict) -> dict:
    camp = str(body.get("id") or "")
    if not camp:
        return {k: body.get(k) for k in ("name", "url", "rate", "brief")}
    try:
        return campaigns.for_creator(camp)
    except LookupError:
        raise HTTPException(404, "That campaign isn't listed any more.")
    except Exception:
        raise HTTPException(503, "Couldn't load that campaign just now. Try again in a few minutes.")


@app.post("/api/creators/{cid}/campaigns")
def creator_campaign_add(cid: str, body: dict = Body(...)):
    """Add a campaign to a creator; a creator can be clipped for several. With "id" it is a listed campaign and its
    name, link, pay and brief are filled in; without, it is set up by hand (name, url, rate, brief). The hashtags
    in the brief go onto every post."""
    _throttle("ccamp:" + ctx.uid(), 60, 600)
    if not creators.get(cid):
        raise HTTPException(404, "No such streamer")
    entry = _listed_or_hand(body)
    try:
        return _campaign_done(cid, *creators.add_campaign(cid, entry), "Campaign added")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/creators/{cid}/campaigns/{key}")
def creator_campaign_edit(cid: str, key: str, body: dict = Body(...)):
    _throttle("ccamp:" + ctx.uid(), 60, 600)
    try:
        return _campaign_done(cid, *creators.edit_campaign(cid, key, body), "Campaign changed")
    except KeyError:
        raise HTTPException(404, "That campaign isn't on this streamer any more.")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/creators/{cid}/campaigns/{key}")
def creator_campaign_drop(cid: str, key: str):
    try:
        c, e = creators.drop_campaign(cid, key)
    except KeyError:
        raise HTTPException(404, "That campaign isn't on this streamer any more.")
    return _campaign_done(cid, c, e, [], "Campaign removed")


@app.post("/api/my-campaigns/{key}/logo/brand")
def my_campaign_logo_brand(key: str):
    campaign_logo_brand("", key)
    return creators.campaign(None, key)


@app.post("/api/creators/{cid}/campaigns/{key}/logo/brand")
def campaign_logo_brand(cid: str, key: str):
    """Use the picture a listed campaign's brand shows on its page as that campaign's clip logo."""
    _throttle("logo:" + ctx.uid(), 20, 600)
    c, e = _campaign_or_404(cid, key)
    try:
        got = campaigns.brand_logo(e["id"]) if e["id"] else None
    except Exception:
        got = None
    ext = {"image/webp": ".webp", "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif"}.get(got[1]) if got else None
    if not ext or len(got[0]) > MAX_LOGO_MB * 1024 * 1024:
        raise HTTPException(404, "This campaign has no brand picture to use. Upload the logo from its brief instead.")
    name = f"logo-{key}{ext}"
    (creators.lib_logo_dir() / name).write_bytes(got[0])
    return creators.set_logo(cid, key, name)


@app.post("/api/discover/follow")
def discover_follow(body: dict = Body(...)):
    """Clip this streamer 24/7: add them as a creator (or use the one already added) with auto-record on, and if
    they are live right now, start recording straight away. With "record": false they are only added: nothing is
    recorded and auto-record stays as it is, until the person says so."""
    only_add = body.get("record") is False
    _throttle("dfollow:" + ctx.uid(), 20, 600)
    name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:60]
    raw = body.get("channels")
    if not name or not isinstance(raw, dict):
        raise HTTPException(400, "Pick a streamer first.")
    chs = {k: creators.channel_link(str(v).strip()[:300]) for k, v in raw.items() if k in creators.PLATFORMS and str(v or "").strip()}
    if not chs:
        raise HTTPException(400, "Pick a streamer first.")
    _channel_ok({"channels": chs})
    want = {u.rstrip("/").lower() for u in chs.values()}
    mine = next((c for c in creators.all_creators() if want & {u.rstrip("/").lower() for u in c["channels"].values()}), None)
    try:
        if mine:
            c = creators.update(mine["id"], {"channels": {**chs, **mine["channels"]}, **({} if only_add else {"auto_watch": True})})
        else:
            if len(creators.all_creators()) >= config.MAX_CREATORS:
                raise HTTPException(400, f"This server allows {config.MAX_CREATORS} creators per account.")
            first = chs.get(str(body.get("live_on") or "")) or next(iter(chs.values()))
            c = creators.create({"name": name, "channels": chs, "channel": first, "auto_watch": not only_add})
            creators.log(c["id"], "Added from the suggestions" if only_add else "Added from Live now: clipping 24/7 whenever they go live")
    except ValueError as e:
        raise HTTPException(400, str(e))
    profiles.refresh(c["id"], force=True)
    s = live.active_for(c["id"])
    if s:
        s.settings = c
    if only_add:
        return {"creator": c, "existed": bool(mine), "recording": bool(s), "waiting_for": ""}
    others = [x["name"] for x in creators.all_creators() if x["id"] != c["id"] and live.active_for(x["id"])]
    waiting = others[0] if not s and len(others) >= config.MAX_LIVE_PER_USER else ""
    if not s and not waiting:
        live.check_now(c["id"])
    return {"creator": c, "existed": bool(mine), "recording": bool(s), "waiting_for": waiting}


@app.get("/api/creators/{cid}/avatar")
def creator_avatar(cid: str, p: str = ""):
    c = creators.get(cid)
    if not c:
        raise HTTPException(404)
    key = p if p in creators.PLATFORMS else creators.platform_key(c["channel"])
    prof = (c.get("profiles") or {}).get(key) or {}
    f = creators.root(cid) / f"avatar-{key}.img"
    if not f.is_file() or prof.get("pic") not in ("image/jpeg", "image/png", "image/webp"):
        raise HTTPException(404)
    return FileResponse(f, media_type=prof["pic"], headers={"Cache-Control": "private, max-age=86400"})


MAX_LOGO_MB = 25


@app.post("/api/my-campaigns/{key}/logo")
async def my_campaign_logo(key: str, file: UploadFile = File(...)):
    await campaign_logo("", key, file)
    return creators.campaign(None, key)


@app.post("/api/creators/{cid}/campaigns/{key}/logo")
async def campaign_logo(cid: str, key: str, file: UploadFile = File(...)):
    """A campaign's logo: a picture, an animated GIF or a short video, put on every clip made for that campaign."""
    _throttle("logo:" + ctx.uid(), 20, 600)
    _campaign_or_404(cid, key)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in creators.LOGO_TYPES:
        raise HTTPException(400, "Upload a PNG, JPG, WebP or GIF picture, or an MP4, MOV or WebM video.")
    dest = creators.lib_logo_dir() / f"logo-{key}{ext}"
    tmp = dest.with_suffix(ext + ".part")
    size = 0
    try:
        with tmp.open("wb") as f:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_LOGO_MB * 1024 * 1024:
                    raise HTTPException(413, f"That logo is too big. The limit is {MAX_LOGO_MB} MB.")
                f.write(chunk)
        def picture(path):          # a logo has no sound: only ask whether ffmpeg can read a picture out of it
            out = media.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                             "-of", "json", str(path)])
            st = (json.loads(out).get("streams") or [{}])[0]
            return {"width": int(st.get("width") or 0), "height": int(st.get("height") or 0)}
        try:
            meta = await run_in_threadpool(picture, tmp)
        except Exception:  # noqa: BLE001
            meta = {}
        if not meta.get("width") or not meta.get("height"):
            raise HTTPException(400, "That file couldn't be read as a picture or video. Try a PNG with a see-through background.")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    c = creators.set_logo(cid, key, dest.name)
    if cid:
        creators.log(cid, f"Logo added to {creators.campaign(c, key)['name']}: it goes on that campaign's new clips")
    return c


@app.delete("/api/my-campaigns/{key}/logo")
def my_campaign_logo_remove(key: str):
    _campaign_or_404("", key)
    creators.set_logo("", key, "")
    return creators.campaign(None, key)


@app.get("/api/my-campaigns/{key}/logo")
def my_campaign_logo_file(key: str):
    return campaign_logo_file("", key)


@app.delete("/api/creators/{cid}/campaigns/{key}/logo")
def campaign_logo_remove(cid: str, key: str):
    _campaign_or_404(cid, key)
    return creators.set_logo(cid, key, "")


@app.get("/api/creators/{cid}/campaigns/{key}/logo")
def campaign_logo_file(cid: str, key: str):
    f = creators.logo_path(None, key)
    if not f:
        raise HTTPException(404)
    kinds = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
             ".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
    return FileResponse(f, media_type=kinds.get(f.suffix.lower(), "application/octet-stream"), headers={"Cache-Control": "private, no-cache"})


@app.get("/api/creators")
def list_creators():
    return _creator_rows()


@app.post("/api/creators")
def new_creator(body: dict = Body(...)):
    _channel_ok(body)
    if len(creators.all_creators()) >= config.MAX_CREATORS:
        raise HTTPException(400, f"This server allows {config.MAX_CREATORS} creators per account.")
    try:
        c = creators.create(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if c.get("channels"):
        profiles.refresh(c["id"], force=True)
    return c


@app.put("/api/creators/{cid}")
def edit_creator(cid: str, body: dict = Body(...)):
    _throttle("cedit:" + ctx.uid(), 60, 600)
    _channel_ok(body)
    try:
        c = creators.update(cid, body)
    except KeyError:
        raise HTTPException(404, "No such streamer")
    except ValueError as e:
        raise HTTPException(400, str(e))
    live.follow_campaign(c)     # new settings and the campaign in use apply to the running recording straight away
    if "channels" in body or "channel" in body:
        profiles.refresh(cid, force=True)
    if body.get("auto_watch") and c.get("auto_watch") and not live.active_for(cid):
        live.check_now(cid)    # if they are live right now, recording starts within seconds
    return c


@app.post("/api/creators/{cid}/live")
def go_live(cid: str, body: dict = Body(default={})):
    _need_verified()
    _need_ai()
    try:
        c = creators.get(cid)
    except ValueError:
        c = None
    if not c:
        raise HTTPException(404, "No such streamer")
    # the stream the user is watching, else where they are live right now, else the channel chosen in Setup
    on_air = [p["channel"] for k, p in (c.get("profiles") or {}).items() if p.get("live") and c["channels"].get(k) == p.get("channel")]
    asked = str((body or {}).get("channel") or "")
    url = asked if asked in c["channels"].values() else c["channel"] if c["channel"] in on_air or not on_air else on_air[0]
    if c.get("skip_stream"):                     # recording by hand again: auto-record is back to normal too
        c.pop("skip_stream", None)
        creators._write(c)
    try:
        return jobs.public(live.start_session(c, url))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/live/watch")
def watch_stream(body: dict = Body(...)):
    _need_verified()
    _need_ai()
    urls = body.get("urls")
    if not urls and body.get("url"):
        urls = [body.get("url")]
    if not urls or not isinstance(urls, list):
        raise HTTPException(400, "Provide at least one stream URL (YouTube, Twitch, or Kick).")
    if len(urls) > 6:
        raise HTTPException(400, "You can watch up to 6 streams simultaneously.")
    current_active = len(live.active_mine())
    if current_active + len(urls) > 6:
        raise HTTPException(400, f"You are already recording {current_active} stream(s). You can run at most 6 streams at once.")
    started_jobs = []
    errors = []
    autopost = body.get("autopost")
    accounts_list = body.get("accounts")
    style = body.get("style")
    layout = body.get("layout")
    for u in urls:
        u_str = str(u or "").strip()
        if not u_str:
            continue
        try:
            job = live.start_stream_url(
                u_str,
                creator_id=body.get("creator_id"),
                autopost=autopost,
                accounts=accounts_list,
                style=style,
                layout=layout
            )
            started_jobs.append(jobs.public(job))
        except ValueError as e:
            errors.append(f"{u_str}: {e}")
        except Exception as e:
            errors.append(f"{u_str}: {e}")
    if not started_jobs and errors:
        raise HTTPException(400, "; ".join(errors))
    ctx.bump()
    return {"started": started_jobs, "count": len(started_jobs), "errors": errors}


@app.get("/api/live/active")
def active_live_streams():
    out = []
    for s in live.active_mine():
        j = s.job
        plat, embed = s._platform_info()
        elapsed = s.samples / live.SR
        sec = int(elapsed)
        last_db = s.db[-1] if s.db else -100.0
        recent_chat = sum(s.chat.get(t, 0) for t in range(max(0, sec - 10), sec)) / 10.0 if (s.chat_on or s.chat_total) else 0.0
        c_obj = creators.get(j.get("creator", ""))
        out.append({
            "job_id": j["id"],
            "creator_id": j.get("creator"),
            "creator_name": c_obj["name"] if c_obj else (j.get("uploader") or "Live Streamer"),
            "title": j.get("title") or j.get("name") or "Live Stream",
            "uploader": j.get("uploader") or "",
            "url": j.get("source", {}).get("url", ""),
            "platform": plat,
            "embed": embed,
            "elapsed": round(elapsed),
            "level": round(last_db, 1),
            "chat_rate": round(recent_chat, 2),
            "chat_total": s.chat_total,
            "chat_on": s.chat_on,
            "spikes": s.spikes,
            "checks": s.checks,
            "clips_count": len(j.get("clips", [])),
            "status": j.get("status", "live"),
            "autopost": bool(s.settings.get("autopost")),
            "accounts": list(s.settings.get("accounts", [])),
            "verdicts": list(reversed(s.verdicts[:3]))
        })
    return {"streams": out, "count": len(out), "max_allowed": 6, "autopost_pref": live.get_live_autopost()}


@app.get("/api/live/autopost")
def get_live_autopost():
    _need_verified()
    return live.get_live_autopost()


@app.post("/api/live/autopost")
def set_live_autopost(body: dict = Body(...)):
    _need_verified()
    res = live.set_live_autopost(body)
    for s in live.active_mine():
        if "autopost" in body:
            s.settings["autopost"] = bool(body["autopost"])
        if "accounts" in body and isinstance(body["accounts"], list):
            s.settings["accounts"] = [str(a) for a in body["accounts"]]
        if s.job.get("creator"):
            try:
                creators.update(s.job["creator"], {
                    "autopost": s.settings.get("autopost", False),
                    "accounts": s.settings.get("accounts", []),
                    "decide_mode": "either",
                    "ai_only_on_spike": False
                })
            except Exception:
                pass
    ctx.bump()
    return res


@app.post("/api/live/post-all")
def post_all_live_clips(body: dict = Body(default={})):
    """Auto-post all finished clips across all active/recent live streams."""
    _need_verified()
    target_accounts = body.get("accounts")
    if not target_accounts:
        pref = live.get_live_autopost()
        target_accounts = pref.get("accounts", [])
    if not target_accounts:
        target_accounts = [a["id"] for a in accounts.list_accounts()]
    if not target_accounts:
        raise HTTPException(400, "No connected social accounts found. Connect YouTube, Instagram or TikTok first.")

    queued_total = 0
    clips_processed = 0
    all_live_jobs = [s.job for s in live.active_mine()]
    for j in jobs.list_jobs():
        if j.get("kind") == "live" and j["id"] not in [x["id"] for x in all_live_jobs]:
            all_live_jobs.append(j)
    for j in all_live_jobs:
        for c in j.get("clips", []):
            if c.get("status") == "done":
                clips_processed += 1
                try:
                    made = posting.enqueue(j, c, target_accounts, now=True)
                    queued_total += len(made)
                except Exception:
                    pass
    ctx.bump()
    return {"ok": True, "queued": queued_total, "clips_count": clips_processed}


@app.post("/api/live/stop-all")
def stop_all_live():
    count = 0
    for s in live.active_mine():
        s.stop()
        count += 1
    ctx.bump()
    return {"ok": True, "stopped": count}


# ---------------------------------------------------------------- whop campaigns & rewards
@app.get("/api/whop/campaigns")
def list_whop_campaigns(category: str = "", q: str = ""):
    camps = whop.list_campaigns(category=category, query=q)
    return {"campaigns": camps, "directory": "demo" if any(c.get("demo") for c in camps) else "live",
            "settings": whop.public_settings()}


@app.post("/api/whop/campaigns/{cid}/clip")
def start_whop_clipping(cid: str):
    try:
        res = whop.start_clipping_campaign(cid, user=ctx.uid())
        ctx.bump()
        return {"ok": True, **res}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/whop/earnings")
def get_whop_earnings():
    return whop.earnings_summary(user=ctx.uid())


@app.get("/api/earnings")
def earnings_all():
    return {"summary": whop.earnings_summary(user=ctx.uid()), "records": earnings.records()}


@app.post("/api/earnings")
def earnings_add(body: dict = Body(...)):
    """An estimate by hand for a campaign that has no rate of its own."""
    try:
        rec = earnings.add("estimated", str(body.get("campaign_id") or ""), body.get("amount"),
                           body.get("currency") or "USD", str(body.get("creator_id") or ""),
                           str(body.get("account_id") or ""), note=str(body.get("note") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    ctx.bump()
    return {"ok": True, "record": rec, "summary": whop.earnings_summary(user=ctx.uid())}


@app.post("/api/earnings/{rid}/confirm")
def earnings_confirm(rid: str, body: dict = Body(...)):
    try:
        rec = earnings.confirm(rid, body.get("reference"), body.get("date"), body.get("amount"),
                              body.get("currency"), str(body.get("file") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    ctx.bump()
    return {"ok": True, "record": rec, "summary": whop.earnings_summary(user=ctx.uid())}


@app.post("/api/earnings/{rid}/paid")
def earnings_paid(rid: str, body: dict = Body(...)):
    try:
        rec = earnings.pay(rid, body.get("reference"), body.get("date"), body.get("amount"),
                           body.get("currency"), str(body.get("file") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    ctx.bump()
    return {"ok": True, "record": rec, "summary": whop.earnings_summary(user=ctx.uid())}


@app.post("/api/whop/settings")
def update_whop_settings(body: dict = Body(...)):
    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid settings format.")
    clean = {}
    if "api_key" in body:
        clean["api_key"] = str(body["api_key"]).strip()[:120]
    whop.save_settings(clean)
    return {"ok": True, "settings": whop.public_settings()}


@app.post("/api/live/{jid}/stop")
def stop_live(jid: str, body: dict = Body(default={})):
    """Stop a recording. `auto` says what auto-record does next: "skip" waits for their next stream (it doesn't
    start this one again), "off" turns auto-record off, anything else leaves it as it is."""
    s = live.mine(jid)
    if not s:
        raise HTTPException(404, "This recording has already ended")
    cid, auto = s.job.get("creator"), str((body or {}).get("auto") or "")
    s.stop()
    if cid and auto in ("skip", "off"):
        c = creators.get(cid)
        if c:
            if auto == "off":
                creators.update(cid, {"auto_watch": False})
            else:
                c["skip_stream"] = True          # cleared by the watcher once they are seen offline
                creators._write(c)
    return {"ok": True}


@app.post("/api/live/{jid}/clip")
def clip_now(jid: str, body: dict = Body(...)):
    s = live.mine(jid)
    if not s or s.ended:
        raise HTTPException(404, "This recording has already ended")
    _throttle("clipnow:" + ctx.uid(), 6, 60, "Give it a moment: your last clips are still being made.")
    if len(s.manual) >= 3:
        raise HTTPException(429, "Give it a moment: your last clips are still being made.")
    try:
        s.clip_last(max(5, min(180, float(body.get("seconds", 30)))))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


# ================================================================ AI usage
@app.get("/api/usage")
def ai_usage():
    return usage.summary({c["id"]: c["name"] for c in creators.all_creators()})


# ---------------------------------------------------------------- the AI key and model, set from the dashboard
# Only the owner (or an admin, when accounts are on) reaches these. The key is never sent back to the page.
def _ai_error(e) -> str:
    return safe.friendly(e, 300).replace(ai.key() or "\0", "<key>")


@app.get("/api/ai")
def ai_get(request: Request):
    _admin(request)
    return ai.public()


@app.put("/api/ai")
def ai_put(request: Request, body: dict = Body(...)):
    _admin(request)
    k = body.get("key")
    try:
        out = ai.save(body.get("provider"), body.get("models"), body.get("base_url") or "",
                      None if k is None or (isinstance(k, str) and not k.strip() and not body.get("remove_key")) else str(k))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    usage.forget_all()
    ctx.bump()
    return out


@app.delete("/api/ai/key")
def ai_remove_key(request: Request):
    _admin(request)
    out = ai.remove_key()
    usage.forget_all()
    ctx.bump()
    return out


@app.post("/api/ai/models")
def ai_models(request: Request, body: dict = Body(default={})):
    _admin(request)
    _throttle("aimodels:" + ctx.uid(), 30, 600)
    try:
        return {"models": ai.list_models(body.get("provider"), body.get("base_url"), body.get("key"))}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        reason = ai.explain(e, str(body.get("provider") or ""))
        raise HTTPException(502, f"The service did not give its list of models. {reason}" if reason else
                            "The service did not give its list of models. Check the key, or type the model yourself.")


@app.post("/api/ai/test")
def ai_test(request: Request):
    _admin(request)
    _throttle("aitest:" + ctx.uid(), 20, 600)
    try:
        return ai.test()
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, ai.explain(e) or "The AI did not answer. Check the key and the model, then try again.")


# ---------------------------------------------------------------- speech models, one per spoken language
# Only the owner (or an admin, when accounts are on) can download or delete them: they are shared by everyone here.
def _speech_lang(lang: str) -> str:
    from . import fetch_model
    if not fetch_model.known(lang):
        raise HTTPException(400, "Cut it by Ai With Atif has no speech model for that language.")
    return lang


@app.get("/api/speech")
def speech_list(request: Request):
    _admin(request)
    from . import fetch_model
    return {"models": [{"lang": k, "label": m[0], "size_mb": m[3], "credit": m[4], "state": fetch_model.status(k),
                        "percent": fetch_model.state[k]["percent"], "error": fetch_model.state[k]["error"],
                        "default": k == fetch_model.DEFAULT} for k, m in fetch_model.MODELS.items()]}


@app.post("/api/speech/{lang}")
def speech_download(request: Request, lang: str):
    _admin(request)
    from . import fetch_model
    fetch_model.start(_speech_lang(lang))
    ctx.bump()
    return speech_list(request)


@app.delete("/api/speech/{lang}")
def speech_remove(request: Request, lang: str):
    _admin(request)
    from . import fetch_model
    try:
        fetch_model.remove(_speech_lang(lang))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    ctx.bump()
    return speech_list(request)


@app.post("/webhooks/meta/deauthorize")
@app.post("/webhooks/meta/data-deletion")
async def meta_removal(request: Request):
    """Meta calls this when someone removes PeakCut in Facebook, or asks for their data to be deleted: their
    connected Instagram accounts are removed here, and a page tells them it was done."""
    form = await request.form()
    try:
        fb_user = await run_in_threadpool(accounts.meta_user, str(form.get("signed_request", "")))
    except ValueError:
        return Response(status_code=400)
    n = await run_in_threadpool(accounts.forget_facebook_user, fb_user)
    code = hashlib.sha256(f"{fb_user}:{time.time()}".encode()).hexdigest()[:16]
    print(f"meta removal: {n} Instagram account(s) removed, code {code}", flush=True)
    return JSONResponse({"url": f"{config.PUBLIC_URL}/data-deletion?code={code}", "confirmation_code": code})


# ================================================================ posting, accounts, settings
@app.get("/api/overview")
def overview():
    return posting.overview()


@app.get("/api/settings")
def get_settings():
    return accounts.public_settings()


@app.put("/api/settings")
def put_settings(body: dict = Body(...)):
    try:
        accounts.save_settings(body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return accounts.public_settings()


@app.get("/api/accounts")
def list_accounts():
    return accounts.list_accounts()


@app.get("/api/accounts/connect/{pid}")
def pending_account(pid: str):
    try:
        return accounts.pending_public(pid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(410, str(e))


@app.post("/api/accounts/connect/confirm")
def confirm_pending_account(body: dict = Body(...)):
    try:
        return accounts.pending_confirm(str(body.get("pending_id") or ""), body.get("account_ids") or body.get("accounts") or [])
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/accounts/connect/cancel")
def cancel_pending_account(body: dict = Body(...)):
    return accounts.pending_cancel(str(body.get("pending_id") or ""))


@app.put("/api/accounts/{aid}/limits")
def put_account_limits(aid: str, body: dict = Body(...)):
    try:
        return accounts.set_limits(aid, daily_cap=body.get("daily_cap"), min_gap_min=body.get("min_gap_min"))
    except LookupError:
        raise HTTPException(404, "That account is not connected.")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/accounts/{aid}/eligibility")
def put_account_eligibility(aid: str, body: dict = Body(...)):
    try:
        return accounts.set_campaign_eligibility(aid, body.get("campaigns") if "campaigns" in body else body.get("allowlist") or [])
    except LookupError:
        raise HTTPException(404, "That account is not connected.")


@app.delete("/api/accounts/{aid}")
def remove_account(aid: str, revoke: int = 0):
    try:
        return accounts.disconnect(aid, revoke=bool(revoke))
    except LookupError:
        return {"ok": True, "id": aid, "disconnected": False}


@app.post("/api/accounts/bulk")
def bulk_accounts(body: dict = Body(...)):
    """Owner bulk actions: limits, campaign assignment, pause/resume or disconnect for many accounts."""
    try:
        return accounts.bulk_update(body.get("account_ids") or body.get("ids") or [], str(body.get("action") or ""),
                                    daily_cap=body.get("daily_cap"), min_gap_min=body.get("min_gap_min"),
                                    campaigns=body.get("campaigns") if "campaigns" in body else body.get("allowlist"),
                                    paused=body.get("paused"))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))


@app.put("/api/accounts/{aid}/approved")
def put_account_approved(aid: str, body: dict = Body(...)):
    """Mark one account as approved for live publishing (used by private_only and approved_accounts_only modes)."""
    try:
        return accounts.set_approved(aid, bool(body.get("approved")))
    except LookupError:
        raise HTTPException(404, "That account is not connected.")


@app.get("/api/platform-capabilities")
def platform_capabilities():
    """What each platform adapter can really do today. Used for capability badges and agent context."""
    from . import adapters
    return {"platforms": adapters.capabilities_public()}


@app.get("/api/publishing/stop")
def publishing_stop_get():
    return posting.stop_status()


@app.post("/api/publishing/stop")
def publishing_stop(body: dict = Body(default={})):
    """Emergency stop: hold every waiting post for the owner and refuse new queue entries."""
    return posting.stop_all(scope=str((body or {}).get("scope") or "all"), user=ctx.uid())


@app.post("/api/publishing/resume")
def publishing_resume():
    """Turn the emergency stop off and put held posts back in the queue."""
    return posting.resume_all(user=ctx.uid())


@app.get("/api/publish-plans")
def publish_plans_list(limit: int = 50):
    return {"plans": publish_plans.list_plans(limit)}


@app.post("/api/publish-plans")
def publish_plans_new(body: dict = Body(...)):
    try:
        return publish_plans.create_plan(str(body.get("job_id") or ""), str(body.get("clip_id") or ""),
                                         body.get("targets") or body.get("accounts") or [],
                                         requires_approval=bool(body.get("requires_approval", True)),
                                         visibility=str(body.get("visibility") or ""))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/publish-plans/{plan_id}")
def publish_plan_get(plan_id: str):
    try:
        return publish_plans.status(plan_id)
    except LookupError as e:
        raise HTTPException(404, str(e))


@app.post("/api/publish-plans/{plan_id}/{action}")
def publish_plan_action(plan_id: str, action: str, body: dict = Body(default={})):
    try:
        if action == "validate":
            return publish_plans.validate_plan(plan_id)
        if action in ("request-approval", "request_approval"):
            return publish_plans.request_approval(plan_id, note=str((body or {}).get("note") or ""))
        if action == "execute":
            return publish_plans.execute_plan(plan_id)
        if action == "retry":
            return publish_plans.retry_job(plan_id, account_id=str((body or {}).get("account_id") or ""),
                                           post_id=str((body or {}).get("post_id") or ""))
        raise HTTPException(404)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/connect-links")
def connect_link_list():
    return {"links": connect_links.list_links(ctx.uid())}


@app.post("/api/connect-links")
def connect_link_new(request: Request, body: dict = Body(...)):
    try:
        link = connect_links.create_link(ctx.uid(), label=body.get("label") or "",
                                         platforms=body.get("platforms"),
                                         expires_hours=body.get("expires_hours", 24),
                                         max_connections=body.get("max_connections", 100),
                                         admin=_req_admin(request))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return {"link": link, "url": link.get("url", "")}


@app.delete("/api/connect-links/{link_id}")
def connect_link_revoke(link_id: str):
    try:
        return connect_links.revoke_link(ctx.uid(), link_id)
    except LookupError as e:
        raise HTTPException(404, str(e))


# ---------------------------------------------------------------- agents (Phase 2: a controlled door)
# An agent gets a token, not the owner's sign-in. The token belongs to one user and carries its own permissions
# (read, or read and jobs:write). Every call is written down, and a repeated idempotency key does the work once.
@app.get("/api/agents/tokens")
def agent_token_list():
    cat = agenttools.catalogue()
    return {"tokens": agenttools.list_tokens(), "permissions": list(agenttools.SCOPES), "address": agenttools.PATH,
            "tools": [t["name"] for t in cat], "catalogue": cat}


@app.post("/api/agents/tokens")
def agent_token_new(body: dict = Body(...)):
    try:
        return agenttools.create_token(str(body.get("label", "")), body.get("scopes") or ["read"])
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/agents/tokens/{tid}")
def agent_token_drop(tid: str):
    try:
        agenttools.revoke(tid)
    except agenttools.Refused as e:
        raise HTTPException(e.status, str(e))
    return {"ok": True}


@app.get("/api/agents/runs")
def agent_runs_list(limit: int = 50):
    """What agents asked for, for the owner to read in the dashboard."""
    return {"runs": agenttools.runs(limit, user=ctx.uid())}


@app.get("/api/agent/v1/tools")
def agent_v1_tools():
    """What this PeakCut offers an agent, with the arguments each tool takes."""
    return {"version": 1, "tools": agenttools.catalogue()}


@app.post("/api/agent/v1/call")
def agent_v1_call(body: dict = Body(...)):
    try:
        return agenttools.call(str(body.get("tool", "")), body.get("args") or {},
                               str(body.get("idempotency_key") or ""))
    except agenttools.Refused as e:
        raise HTTPException(e.status, str(e))


@app.get("/api/agent/v1/runs")
def agent_v1_runs(limit: int = 50):
    """This token's own recent calls: what it asked for and what it got."""
    return {"runs": agenttools.runs(limit)}


@app.get("/api/analytics")
def analytics_get(days: str = "14"):
    """How posting did: what went out, reported views, best posts and the four money numbers kept apart."""
    try:
        return analytics.summary(days=days, user=ctx.uid())
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/analytics/refresh")
def analytics_refresh():
    """Ask for fresh view counts now, instead of waiting for the monitor loop (every 30 minutes)."""
    _throttle("views:" + ctx.uid(), 6, 60)
    try:
        return posting.refresh_views(ctx.uid())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Couldn't check the view counts just now: " + safe.friendly(e, 200))


@app.get("/api/publishing/intelligence")
def publishing_intelligence(days: str = "90"):
    """Account and queue health, blocked posts, best local posting times and learned suggestions. Changes nothing."""
    _throttle("pubintel:" + ctx.uid(), 60, 60)
    try:
        from . import publish_intel
        return publish_intel.intelligence(days=days, user=ctx.uid())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load publishing intelligence just now: " + safe.friendly(e, 200))


@app.get("/api/learning")
def learning_get(days: str = "90"):
    """What past posts show using only platform-reported views. Reads local data; changes nothing."""
    try:
        from . import learning
        return learning.summary(days=days, user=ctx.uid())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load performance learning just now: " + safe.friendly(e, 200))


@app.post("/api/learning/refresh")
def learning_refresh(days: str = "90"):
    """Rebuild and save the local learning profile from current reported post views. It sends nothing."""
    _need_verified()
    _throttle("learning:" + ctx.uid(), 12, 60)
    try:
        from . import learning
        return learning.refresh(days=days, user=ctx.uid())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't refresh performance learning just now: " + safe.friendly(e, 200))


@app.get("/api/learning/history")
def learning_history_get(limit: str = "20"):
    """Versioned learning history with evidence and owner approval status. Reads local data; changes nothing."""
    try:
        from . import autonomy
        return {"history": autonomy.learning_history(limit=int(limit or 20))}
    except (TypeError, ValueError):
        raise HTTPException(400, "limit must be a whole number.")


@app.post("/api/learning/versioned-refresh")
def learning_versioned_refresh(body: dict = Body(...)):
    """Save a versioned learning recommendation. A policy change needs enough evidence and owner approval."""
    _need_verified()
    _throttle("learning:" + ctx.uid(), 12, 60)
    body = body or {}
    try:
        from . import autonomy
        return autonomy.refresh_learning(apply=bool(body.get("apply")), owner_approved=bool(body.get("owner_approved")),
                                         user=ctx.uid())
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/learning/rollback")
def learning_rollback(body: dict = Body(...)):
    """Owner rollback of an approved learning update. Keeps an audit row and never touches safety settings."""
    _need_verified()
    _throttle("learning:" + ctx.uid(), 12, 60)
    body = body or {}
    try:
        from . import autonomy
        return autonomy.rollback_learning(to_version=body.get("to_version"), user=ctx.uid())
    except LookupError:
        raise HTTPException(404, "No learning version with that number.")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/learning/policy")
def learning_policy_get():
    """The learning values the owner approved, with version and time. Read only."""
    from . import autonomy
    return {"policy": autonomy.learning_policy(user=ctx.uid())}


@app.get("/api/warmup")
def warmup_get(account: str = ""):
    """Suggested warm-up posting limits per connected account. Read only; nothing is automated or posted."""
    _throttle("warmup:" + ctx.uid(), 30, 60)
    try:
        from . import warmup
        return warmup.plan(account=account, user=ctx.uid())
    except LookupError:
        raise HTTPException(404, "No connected account with that id.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't build the warm-up plan just now: " + safe.friendly(e, 200))


@app.get("/api/readiness")
def readiness_get(account: str = "", campaign_key: str = ""):
    """Read-only checklist: profile completeness, OAuth health, scopes, limits and warnings. Changes nothing."""
    _throttle("readiness:" + ctx.uid(), 30, 60)
    try:
        from . import readiness
        return readiness.check(account=account, campaign_key=campaign_key, user=ctx.uid())
    except LookupError:
        raise HTTPException(404, "That account or campaign is not saved here.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't build the readiness checklist just now: " + safe.friendly(e, 200))


@app.get("/api/deployment/verify")
def deployment_verify_get():
    """Safe read-only deployment checklist. Nothing is sent to a platform and no secret value is shown."""
    _throttle("deploy:" + ctx.uid(), 12, 60)
    try:
        from . import deployment
        return deployment.verify(user=ctx.uid())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't check the deployment just now: " + safe.friendly(e, 200))


@app.get("/api/autonomy/settings")
def autonomy_settings_get():
    from . import autonomy
    return {"settings": autonomy.get_settings(), "accounts": autonomy.account_summary(),
            "profile_kit": autonomy.profile_kit()}


@app.put("/api/autonomy/settings")
def autonomy_settings_put(body: dict = Body(...)):
    _need_verified()
    _throttle("autonomy:" + ctx.uid(), 30, 60)
    try:
        from . import autonomy
        return {"settings": autonomy.save_settings(body or {})}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/autonomy/runs")
def autonomy_runs_get(limit: str = "20"):
    from . import autonomy
    return {"runs": autonomy.list_runs(limit=int(limit or 20))}


@app.post("/api/autonomy/runs")
def autonomy_run_new(body: dict = Body(...)):
    _need_verified()
    _throttle("autonomy:" + ctx.uid(), 12, 60)
    from . import autonomy
    body = body or {}
    try:
        run = autonomy.create_run(mode=body.get("mode"), goal=str(body.get("goal") or ""),
                                  target=body.get("target") if isinstance(body.get("target"), dict) else {})
        if body.get("advance", True):
            run = autonomy.advance_run(run["id"])
        return {"run": run}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/autonomy/runs/{run_id}")
def autonomy_run_get(run_id: str):
    from . import autonomy
    run = autonomy.get_run(run_id)
    if not run:
        raise HTTPException(404, "No such run.")
    return {"run": run}


@app.post("/api/autonomy/runs/{run_id}/decide")
def autonomy_run_decide(run_id: str, body: dict = Body(...)):
    _need_verified()
    _throttle("autonomy:" + ctx.uid(), 30, 60)
    from . import autonomy
    body = body or {}
    try:
        return {"run": autonomy.owner_decide(run_id, approve=bool(body.get("approve")), note=str(body.get("note") or ""))}
    except LookupError:
        raise HTTPException(404, "No such run.")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/autonomy/runs/{run_id}/advance")
def autonomy_run_advance(run_id: str):
    _need_verified()
    from . import autonomy
    try:
        return {"run": autonomy.advance_run(run_id)}
    except LookupError:
        raise HTTPException(404, "No such run.")


@app.get("/api/autonomy/report")
def autonomy_report_get(date: str = ""):
    from . import autonomy
    rep = autonomy.daily_report(date=date or None)
    return {"date": rep.get("date"), "summary": rep.get("summary"), "sheet_names": rep.get("sheet_names"),
            "sheets": rep.get("sheets")}


@app.get("/api/autonomy/report.xlsx")
def autonomy_report_download(date: str = ""):
    """Owner-only Excel download of the daily report. Same workbook as the local and Drive export."""
    from . import autonomy
    _throttle("autonomyreport:" + ctx.uid(), 20, 60)
    try:
        rep = autonomy.daily_report(date=date or None)
        from . import xlsx
        book = xlsx.build(rep.get("sheets") or [])
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't make the Excel report just now: " + safe.friendly(e, 200))
    filename = f"PeakCut-daily-{rep.get('date') or date or 'report'}.xlsx"
    return Response(content=book, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "private, no-store"})


@app.get("/api/revenue")
def revenue_get():
    """Estimated, confirmed and paid money kept apart, with a row per campaign and evidence details."""
    _throttle("revenue:" + ctx.uid(), 60, 60)
    try:
        from . import revenue
        return revenue.summary(user=ctx.uid())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load revenue just now: " + safe.friendly(e, 200))


@app.post("/api/revenue/import")
def revenue_import(body: dict = Body(...)):
    """Import confirmed/paid records from an owner CSV. Rows need a reference, date and amount; nothing is guessed."""
    _need_verified()
    _throttle("revimport:" + ctx.uid(), 20, 60)
    rows = body.get("rows") if isinstance(body, dict) else None
    text = body.get("csv") if isinstance(body, dict) else None
    try:
        from . import revenue
        return revenue.import_statement(csv_text=text, rows=rows, user=ctx.uid(),
                                        preview=bool(isinstance(body, dict) and body.get("preview")))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't import the statement just now: " + safe.friendly(e, 200))


@app.get("/api/operations")
def operations_get():
    """What needs the owner now, plus the daily operations report. Changes nothing."""
    _throttle("ops:" + ctx.uid(), 60, 60)
    try:
        from . import operations
        return operations.status(user=ctx.uid())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load operations just now: " + safe.friendly(e, 200))


@app.get("/api/operations/plan")
def operations_plan_get(account: str = "", limit: int = 5):
    """Safe next campaign steps per connected account from saved campaigns and source candidates."""
    _throttle("opsplan:" + ctx.uid(), 60, 60)
    try:
        from . import operations
        return operations.plan(account=account, limit=limit, user=ctx.uid())
    except LookupError:
        raise HTTPException(404, "No connected account with that id.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't build the operations plan just now: " + safe.friendly(e, 200))


@app.post("/api/operations/patrol")
def operations_patrol():
    """Refresh the local learning profile and save a patrol report. Starts, approves and publishes nothing."""
    _need_verified()
    _throttle("opspatrol:" + ctx.uid(), 12, 60)
    try:
        from . import operations
        return operations.patrol(user=ctx.uid())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't run the patrol just now: " + safe.friendly(e, 200))


@app.post("/api/operations/report")
def operations_report_send():
    """Send the current operations report to the channels set up in Settings. Sends nothing when none is set."""
    _need_verified()
    _throttle("opsreport:" + ctx.uid(), 6, 60)
    try:
        from . import operations
        return operations.send_report(user=ctx.uid())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't send the report just now: " + safe.friendly(e, 200))


@app.get("/api/supervisor/preflight")
def supervisor_preflight_get():
    """Read-only Hermes preflight: health, publish mode, accounts, approvals, runs, queue and campaign freshness."""
    _throttle("suppre:" + ctx.uid(), 60, 60)
    try:
        from . import supervisor
        return supervisor.preflight(user=ctx.uid())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't run the supervisor preflight just now: " + safe.friendly(e, 200))


@app.get("/api/supervisor/decisions")
def supervisor_decisions_get(run_id: str = "", limit: int = 50):
    """Saved Hermes planner decisions for the owner to audit. They approve nothing."""
    _throttle("supdec:" + ctx.uid(), 60, 60)
    try:
        from . import supervisor
        return supervisor.decisions(limit=limit, run_id=run_id, user=ctx.uid())
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, "Couldn't load supervisor decisions just now: " + safe.friendly(e, 200))


@app.get("/api/agent-overview")
def agent_overview():
    """One read for the agent Overview screen: pipeline counts, services and the queue to watch."""
    from . import agentloop, campaign_intel
    uid = ctx.uid()
    today = time.strftime("%Y-%m-%d", time.localtime())
    try:
        st = campaigns.status()
    except Exception:  # noqa: BLE001
        st = {}
    try:
        my_camps = creators.lib_all()
    except Exception:  # noqa: BLE001
        my_camps = []
    try:
        new_today = sum(1 for r in campaign_intel.saved(limit=200)
                        if time.strftime("%Y-%m-%d", time.localtime(float(r.get("first_seen") or 0))) == today)
    except Exception:  # noqa: BLE001
        new_today = 0
    try:
        accs = accounts.list_accounts()
    except Exception:  # noqa: BLE001
        accs = []
    try:
        all_jobs = jobs.list_jobs()
    except Exception:  # noqa: BLE001
        all_jobs = []
    making = sum(1 for j in all_jobs if j.get("status") in ("queued", "running", "live"))
    clips_today = sum(1 for j in all_jobs for k in (j.get("clips") or [])
                      if k.get("status") == "done"
                      and time.strftime("%Y-%m-%d", time.localtime(float(k.get("made_at") or j.get("created") or 0))) == today)
    try:
        aps = approvals.list_for(user=uid, limit=200)
    except Exception:  # noqa: BLE001
        aps = []
    try:
        an = analytics.summary(days=14, user=uid)
    except Exception:  # noqa: BLE001
        an = {}
    try:
        ov = posting.overview()
    except Exception:  # noqa: BLE001
        ov = {}
    try:
        q = posting.queue(limit=30)
    except Exception:  # noqa: BLE001
        q = []
    try:
        runs = agentloop.list_runs(limit=20)
    except Exception:  # noqa: BLE001
        runs = []
    try:
        drv = drive.public_status(uid)
    except Exception:  # noqa: BLE001
        drv = {}
    try:
        ai_ready = bool(ai.ready())
    except Exception:  # noqa: BLE001
        ai_ready = False
    published = an.get("posts") or {}
    views = an.get("views") or {}
    today_ts = time.mktime(time.strptime(today, "%Y-%m-%d"))
    recent_runs = [{k: r.get(k) for k in ("id", "goal", "state", "stage", "stage_title", "account_name",
                                          "platform_label", "job_id", "reason", "gate", "created_at", "updated_at")}
                   for r in runs[:6]]
    return {
        "today": today,
        "campaigns": {"found": int(st.get("count") or 0), "new_today": new_today,
                      "last_checked": st.get("last_checked") or 0,
                      "last_checked_text": st.get("last_checked_text") or "",
                      "ok": bool(st.get("ok")), "error": st.get("error") or "",
                      "enabled": bool(st.get("enabled")), "every": st.get("every") or 1800,
                      "followed": len(my_camps),
                      "followed_ready": sum(1 for e in my_camps if e.get("ready", True))},
        "content": {"videos_making": making, "clips_today": clips_today,
                    "creators": len(creators.all_creators()),
                    "runs_active": sum(1 for r in runs if r.get("state") == "running"),
                    "runs_waiting": sum(1 for r in runs if r.get("state") == "waiting"),
                    "runs_paused": sum(1 for r in runs if r.get("state") == "paused"),
                    "runs_total": len(runs)},
        "approvals": {"waiting": sum(1 for a in aps if a.get("state") == "waiting"),
                      "approved_today": sum(1 for a in aps if a.get("state") == "approved"
                                            and float(a.get("decided_at") or 0) >= today_ts)},
        "publishing": {"waiting": int(published.get("waiting") or 0),
                       "posted_today": sum(1 for p in q if p.get("status") == "posted"
                                           and time.strftime("%Y-%m-%d", time.localtime(float(p.get("posted_at") or 0))) == today),
                       "posted_total": posting.posted(),
                       "failed": int(published.get("failed") or 0),
                       "paused": bool(ov.get("paused"))},
        "monitor": {"views_total": int(views.get("reported_total") or 0),
                    "posts_reported": int(views.get("posts_reported") or 0),
                    "posts_not_reported": int(views.get("posts_not_reported") or 0),
                    "posted": int(published.get("posted") or 0),
                    "earnings": an.get("earnings") or {},
                    "daily": an.get("daily") or [], "top": an.get("top") or []},
        "services": {"ai_ready": ai_ready, "accounts": len(accs), "analytics_every_min": 30,
                     "drive": drv},
        "runs": recent_runs,
        "queue": q,
    }


# ---------------------------------------------------------------- approvals (Phase 6: before publishing)
# An agent asks; only the owner answers. These routes are on the dashboard's own address, and the gate sends an
# agent token only to /api/agent/v1/, so no token can approve its own request.
@app.get("/api/approvals")
def approvals_list(state: str = ""):
    return {"approvals": approvals.list_for(state, user=ctx.uid())}


def _approval_answer(aid: str, approve: bool, body) -> dict:
    try:
        out = approvals.decide(aid, approve, note=str((body or {}).get("note") or ""))
    except LookupError:
        raise HTTPException(404, "No such approval request.")
    except ValueError as e:
        raise HTTPException(409, str(e))
    from . import agentloop
    agentloop.wake()                # a waiting agent run can go on now
    return out


@app.post("/api/approvals/{aid}/withdraw")
def approvals_withdraw(aid: str, body: dict = Body(None)):
    """The owner takes back an auto-approved clip before it goes out. Only the owner's session can ask."""
    try:
        return approvals.withdraw(aid, note=str((body or {}).get("note") or ""))
    except LookupError:
        raise HTTPException(404, "No such approval request.")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/approvals/{aid}/approve")
def approvals_approve(aid: str, body: dict = Body(None)):
    return _approval_answer(aid, True, body)


@app.post("/api/approvals/{aid}/reject")
def approvals_reject(aid: str, body: dict = Body(None)):
    return _approval_answer(aid, False, body)


# ---------------------------------------------------------------- in-app agent loop (Automation tab)
# The owner's own loop: one policy per social account, runs, stop and approve-start. These sit on the dashboard's
# own address like approvals, so an agent token cannot reach them.
@app.get("/api/agent-loop")
def agent_loop_get():
    from . import agentloop
    return {"accounts": accounts.list_accounts(), "policies": agentloop.list_policies(),
            "runs": agentloop.list_runs(), "stages": agentloop.STAGE_TITLES}


@app.put("/api/agent-loop/policy/{account}")
def agent_loop_policy(account: str, body: dict = Body(...)):
    from . import agentloop
    try:
        return {"policy": agentloop.save_policy(account, body or {})}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/agent-loop/runs")
def agent_loop_run_new(body: dict = Body(...)):
    from . import agentloop
    body = body or {}
    try:
        run = agentloop.create_run(account=str(body.get("account") or ""), url=str(body.get("url") or ""),
                                   job_id=str(body.get("job_id") or ""), campaign_key=str(body.get("campaign_key") or ""),
                                   creator_id=str(body.get("creator_id") or ""), goal=str(body.get("goal") or ""),
                                   urls=body.get("urls") if isinstance(body.get("urls"), list) else [],
                                   job_ids=body.get("job_ids") if isinstance(body.get("job_ids"), list) else [])
    except LookupError:
        raise HTTPException(404, "No video with that id.")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"run": run}


@app.delete("/api/agent-loop/runs/finished")
def agent_loop_runs_clear():
    from . import agentloop
    return {"removed": agentloop.clear_finished()}


@app.post("/api/agent-loop/runs/{run_id}/stop")
def agent_loop_run_stop(run_id: str):
    from . import agentloop
    try:
        return {"run": agentloop.stop_run(run_id)}
    except LookupError:
        raise HTTPException(404, "No such run.")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/agent-loop/runs/{run_id}/pause")
def agent_loop_run_pause(run_id: str):
    from . import agentloop
    try:
        return {"run": agentloop.pause_run(run_id)}
    except LookupError:
        raise HTTPException(404, "No such run.")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/agent-loop/runs/{run_id}/resume")
def agent_loop_run_resume(run_id: str):
    from . import agentloop
    try:
        return {"run": agentloop.resume_run(run_id)}
    except LookupError:
        raise HTTPException(404, "No such run.")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.post("/api/agent-loop/runs/{run_id}/approve-start")
def agent_loop_run_approve_start(run_id: str):
    from . import agentloop
    try:
        return {"run": agentloop.approve_start(run_id)}
    except LookupError:
        raise HTTPException(404, "No such run.")
    except ValueError as e:
        raise HTTPException(409, str(e))


# ---------------------------------------------------------------- Google Drive storage (it uses the same Google app)
@app.get("/oauth/drive/start")
def drive_connect_start():
    try:
        return RedirectResponse(drive.connect_url(), 303)
    except ValueError as e:
        return RedirectResponse("/app/settings/storage?drive_error=" + quote(str(e)), 303)


@app.get("/oauth/drive/callback")
def drive_connect_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    if error or not code:
        why = "you cancelled" if error == "access_denied" else (error_description or error or "no sign-in code came back")
        return RedirectResponse("/app/settings/storage?drive_error=" + quote(f"Google Drive was not connected: {why[:160]}."), 303)
    try:
        _throttle("connect:" + ctx.uid(), 30, 600)
        drive.connect_finish(code, state)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        return RedirectResponse("/app/settings/storage?drive_error=" + quote("Google Drive was not connected: " + safe.friendly(e, 300)), 303)
    return RedirectResponse("/app/settings/storage?drive_connected=1", 303)


# ---------------------------------------------------------------- bulk connect links (public, token in the path)
# One link made by the owner can connect many accounts. The link is a bearer capability: it works in any browser
# without a dashboard login, but only for the owner's workspace, only for its platforms, and only until expiry,
# revoke or its connection limit. It never contains app secrets or account tokens.
LINK_CSS = """
:root{--bg:#f5f2ea;--card:#fffdf8;--text:#20241f;--muted:#5d655b;--line:#ddd6c8;--brand:#255f3a;--brand-deep:#1b4a2c;
--ok:#1f6b3d;--bad:#9b2c2c;--badbg:#fbeceb;--okbg:#eaf5ee}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:680px;margin:0 auto;padding:28px 16px 48px}.top{display:flex;align-items:center;gap:10px;margin-bottom:18px}
.top img{width:34px;height:34px;border-radius:8px}.top b{font-size:17px}.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px}
h1{font-size:23px;margin:0 0 8px}h2{font-size:17px;margin:0 0 8px}p{margin:0 0 12px}.sub{color:var(--muted);font-size:13.5px}
.note{border-radius:10px;padding:11px 13px;margin:0 0 14px;font-size:14px}.note.bad{background:var(--badbg);color:var(--bad)}
.note.ok{background:var(--okbg);color:var(--ok)}.note.info{background:#f1efe7;color:var(--text)}
.plat{border:1px solid var(--line);border-radius:12px;padding:15px;margin:0 0 12px;background:#fff}
.plat .row{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}.plat b{font-size:16px}
.btn{display:inline-block;border:1px solid var(--line);border-radius:9px;padding:9px 14px;background:#fff;color:var(--text);
font:inherit;font-weight:600;text-decoration:none;cursor:pointer}.btn:hover{background:#f1efe7;color:var(--brand-deep)}
.btn.primary{background:var(--brand);border-color:var(--brand);color:#fff}.btn.primary:hover{background:var(--brand-deep);color:#fff}
.btn[disabled]{opacity:.5;cursor:not-allowed}.choices label{display:flex;gap:9px;align-items:flex-start;padding:8px 0;border-top:1px solid var(--line)}
.choices input{margin-top:3px}.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.accounts{list-style:none;padding:0;margin:0}.accounts li{padding:7px 0;border-top:1px solid var(--line);font-size:14px}
.tag{display:inline-block;font-size:12px;padding:2px 8px;border-radius:999px;background:#f1efe7;color:var(--muted);margin-left:6px}
form{display:inline;margin:0}.foot{color:var(--muted);font-size:12.5px;margin-top:18px}
"""


def _link_base(token: str) -> str:
    return "/connect/" + token


def _link_redirect(path: str, **q):
    from urllib.parse import urlencode as _ue
    clean = {k: str(v)[:400] for k, v in q.items() if v not in (None, "")}
    return RedirectResponse(path + ("?" + _ue(clean) if clean else ""), 303)


def _link_page_response(token: str, *, error: str = "", connected: str = "", review: str = "", admin: bool = False):
    row = connect_links.resolve_token(token)
    if not row:
        body = ("<!doctype html><html lang='en'><meta charset='utf-8'><meta name='robots' content='noindex'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'><title>Connect link not found</title>"
                f"<style>{LINK_CSS}</style><div class='wrap'><div class='card'><h1>This connect link is not valid</h1>"
                "<p>Check the address, or ask the owner for a new link.</p></div></div></html>")
        return HTMLResponse(body, 404, headers={"Cache-Control": "private, no-store"})
    link = connect_links.public_link(token) or connect_links._public(row)
    base = _link_base(token)
    esc = _html.escape
    status = link.get("status", "active")
    pending, pend_err = None, ""
    if review and status == "active":
        try:
            with ctx.as_user(row["user"]):
                pending = accounts.pending_public(review, link_id=row["id"])
        except LookupError as e:
            pend_err = str(e) or "This sign-in confirmation was not found. Press Connect again."
        except ValueError as e:
            pend_err = str(e) or "This sign-in confirmation expired. Press Connect again."
    notes = []
    if error:
        notes.append(f"<div class='note bad' role='alert'>{esc(str(error)[:420])}</div>")
    if connected:
        name = connect_links.PLATFORM_NAMES.get(connected, "Social")
        msg = f"{name} account connected. You can connect another account below."
        if status == "full":
            msg += " This link has now reached its account limit."
        notes.append(f"<div class='note ok' role='status'>{esc(msg)}</div>")
    if pend_err:
        notes.append(f"<div class='note bad' role='alert'>{esc(pend_err)}</div>")
    if status == "revoked":
        notes.append("<div class='note bad'>This connect link was turned off by its owner.</div>")
    elif status == "expired":
        notes.append("<div class='note bad'>This connect link has expired. Ask the owner for a new link.</div>")
    elif status == "full":
        notes.append("<div class='note info'>This link has reached its account limit. Already connected accounts stay connected.</div>")
    title = "Connect social accounts"
    label = link.get("label") or ""
    label_html = f"<p class='sub'>{esc(label)}</p>" if label else ""
    pending_html = ""
    if pending:
        choices = "".join(
            f"<label><input type='checkbox' name='account_ids' value='{esc(c.get('id', ''))}' "
            f"{'checked' if len(pending.get('candidates') or []) == 1 else ''}>"
            f"<span><b>{esc(c.get('name') or 'YouTube channel')}</b><br><span class='sub'>Channel ID "
            f"{esc(c.get('provider_account_id') or '')}{(' · ' + esc(c.get('handle'))) if c.get('handle') else ''}</span></span></label>"
            for c in (pending.get("candidates") or []))
        steps = " ".join(str(x) for x in (pending.get("use_another_account_steps") or []))
        pending_html = f"""<div class="plat" style="margin-top:16px">
          <h2>Confirm the YouTube channel to connect</h2>
          <p class="sub">Check the channel below. Nothing is saved until you press Confirm. To use a different Google account, press Cancel and then Connect YouTube again; Google shows its account chooser.</p>
          <form method="post" action="{esc(base)}/confirm">
            <input type="hidden" name="pending_id" value="{esc(pending['pending_id'])}">
            <div class="choices">{choices}</div>
            <p class="sub">{esc(steps)}</p>
            <div class="actions"><button class="btn primary" type="submit">Confirm and connect</button></div>
          </form>
          <form method="post" action="{esc(base)}/cancel" style="display:block;margin-top:8px">
            <input type="hidden" name="pending_id" value="{esc(pending['pending_id'])}">
            <button class="btn" type="submit">Cancel</button>
          </form>
        </div>"""
    plat_html = ""
    if status == "active":
        hints = {
            "youtube": "Google shows its account chooser, so you can pick another Google account already signed in to this browser. One Google account with more than one channel asks you to tick the channels on this page.",
            "instagram": "Sign in with the Instagram or Facebook account you want to connect. If the browser is already signed in to a different account, choose “Add another account” on Meta's page, or use a private window.",
            "tiktok": "TikTok may use the account already signed in to this browser. To add a different account, sign out of TikTok first or use a private window, then press Connect again.",
            "twitch": "Sign in on Twitch's own page. Twitch is used for channel identity and live clips only; it does not accept video uploads from this server.",
        }
        for pf in link.get("platforms") or []:
            name = connect_links.PLATFORM_NAMES.get(pf, pf)
            if accounts.can_connect(pf):
                if accounts.app_open(pf) or admin:
                    action = f'<a class="btn primary" href="{esc(base)}/start/{pf}">Connect {esc(name)}</a>'
                else:
                    action = '<span class="tag">Only an admin can use this while it is kept to testers</span>'
            else:
                action = f'<span class="tag">Not set up on this server yet</span>'
            plat_html += (f'<div class="plat"><div class="row"><div><b>{esc(name)}</b>'
                          f'<p class="sub" style="margin:4px 0 0">{esc(hints.get(pf, ""))}</p></div><div>{action}</div></div></div>')
        plat_html += ('<p class="sub">Connected an account? Press “Connect another account” for the platform again. '
                      'Every account is saved separately. A second sign-in with the same account updates its sign-in '
                      'and keeps its limits and campaign settings.</p>')
    connected_rows = [x for x in (link.get("connected") or []) if isinstance(x, dict)]
    conn_html = ""
    if connected_rows:
        items = "".join(
            f"<li><b>{esc(x.get('name') or 'Account')}</b>"
            f"<span class='tag'>{esc(connect_links.PLATFORM_NAMES.get(x.get('platform'), x.get('platform') or ''))}</span></li>"
            for x in connected_rows[-20:])
        conn_html = (f"<div style='margin-top:18px'><h2>Connected with this link ({link.get('connections', 0)})</h2>"
                     f"<ul class='accounts'>{items}</ul></div>")
    until = time.strftime("%d %b %Y, %H:%M UTC", time.gmtime(float(link.get("expires_at") or 0)))
    remaining = max(0, int(link.get("max_connections") or 0) - int(link.get("connections") or 0))
    body = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="robots" content="noindex,nofollow"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="strict-origin-when-cross-origin"><title>{esc(title)} · Cut it by Ai With Atif</title>
<style>{LINK_CSS}</style><div class="wrap">
<div class="top"><img src="/brand/cut-it-icon-64.png" alt=""><b>Cut it by Ai With Atif</b></div>
<div class="card"><h1>{esc(title)}</h1>{label_html}{''.join(notes)}
<p class="sub">Link works until {esc(until)}. Accounts left on this link: {remaining}. Use this page in the browser where your accounts are already signed in.</p>
{plat_html}{pending_html}{conn_html}
<p class="foot">This page needs no Cut it by Ai With Atif sign-in. The link is like a key: share it only with people you trust. The owner can turn it off at any time. Passwords are entered only on the platform's own page and are never seen by Cut it by Ai With Atif.</p>
</div></div></html>"""
    return HTMLResponse(body, headers={"Cache-Control": "private, no-store", "Pragma": "no-cache"})


@app.get("/connect/{token}")
def connect_link_page(request: Request, token: str, error: str = "", connected: str = "", review: str = ""):
    row = connect_links.resolve_token(token)
    return _link_page_response(token, error=error[:420], connected=connected[:20], review=review[:120],
                               admin=_link_admin(request, row) if row else False)


@app.get("/connect/{token}/start/{platform}")
def connect_link_start(request: Request, token: str, platform: str):
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    base = _link_base(token)
    row = connect_links.resolve_token(token)
    if not row:
        raise HTTPException(404, "This connect link is not valid.")
    try:
        if not accounts.can_connect(platform):
            raise ValueError(f"Connecting {accounts.PLATFORM_NAMES[platform]} isn't set up on this server yet. Ask the owner to set up the server's app.")
        _throttle("connect-link:" + str(row.get("id") or ""), 60, 600)
        state, link_row = connect_links.start_state(token, platform, admin=_link_admin(request, row))
        url = accounts.authorization_url(platform, state)
    except LookupError:
        raise HTTPException(404, "This connect link is not valid.") from None
    except ValueError as e:
        return _link_redirect(base, error=str(e))
    return RedirectResponse(url, 303)


@app.post("/connect/{token}/confirm")
async def connect_link_confirm(token: str, request: Request):
    row = connect_links.resolve_token(token)
    if not row:
        raise HTTPException(404, "This connect link is not valid.")
    base = _link_base(token)
    form = await request.form()
    pid = str(form.get("pending_id") or "")
    ids = [str(x) for x in form.getlist("account_ids") if str(x).strip()]
    try:
        connect_links.ensure_active(row["id"])
        if not accounts.app_open("youtube") and not _link_admin(request, row):
            raise ValueError("YouTube is kept to testers only right now. Only an admin can use this connect link for it.")
        _throttle("connect-link:" + str(row.get("id") or ""), 60, 600)
        with ctx.as_user(row["user"]):
            result = accounts.pending_confirm(pid, ids, link_id=row["id"])
        connect_links.record_accounts(row["id"], result.get("accounts") or [])
    except HTTPException:
        raise
    except LookupError as e:
        return _link_redirect(base, error=str(e) or "This sign-in confirmation was not found. Press Connect again.")
    except Exception as e:  # noqa: BLE001
        return _link_redirect(base, error=safe.friendly(e, 360))
    return _link_redirect(base, connected="youtube")


@app.post("/connect/{token}/cancel")
async def connect_link_cancel(token: str, request: Request):
    row = connect_links.resolve_token(token)
    if not row:
        raise HTTPException(404, "This connect link is not valid.")
    base = _link_base(token)
    form = await request.form()
    pid = str(form.get("pending_id") or "")
    try:
        with ctx.as_user(row["user"]):
            accounts.pending_cancel(pid, link_id=row["id"])
    except Exception:  # noqa: BLE001 - cancel is best effort and saves nothing
        pass
    return _link_redirect(base)


# ---------------------------------------------------------------- connecting YouTube, Instagram and TikTok
# Connect sends the browser to the platform's own sign-in page; the platform sends it back here, and the person lands
# on Settings, Connected apps, with the account added (or a message saying what went wrong).
def _back(**q):
    from urllib.parse import urlencode as _ue
    return RedirectResponse("/app/settings/apps?" + _ue(q), 303)


@app.get("/oauth/{platform}/start")
def connect_start(request: Request, platform: str, profile: int = 0, login_hint: str = ""):
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    if not accounts.app_open(platform) and not getattr(_me(request), "is_admin", False):
        return _back(connect_error=f"Connecting {accounts.PLATFORM_NAMES[platform]} isn't open to everyone here yet. An admin can open it in Settings, Connected apps.")
    if profile and platform != "youtube":
        raise HTTPException(404)
    try:
        return RedirectResponse(accounts.connect_url(platform, profile=bool(profile), login_hint=login_hint), 303)
    except ValueError as e:
        return _back(connect_error=str(e))


@app.get("/oauth/{platform}/callback")
def connect_callback(request: Request, platform: str, code: str = "", state: str = "", error: str = "",
                     error_description: str = "", error_reason: str = ""):
    if platform not in accounts.PLATFORM_NAMES:
        raise HTTPException(404)
    name = accounts.PLATFORM_NAMES[platform]
    link_row = connect_links.consume_state(state, platform)
    if link_row:
        link_path = connect_links.link_path(link_row)
        if not link_path:
            raise HTTPException(404, "This connect link is not valid.")
        if error or not code:
            why = "you cancelled" if error in ("access_denied",) or error_reason == "user_denied" else (error_description or error or "no sign-in code came back")
            return _link_redirect(link_path, error=f"{name} was not connected: {why[:160]}.")
        try:
            connect_links.ensure_active(link_row["id"])
            if not accounts.app_open(platform) and not _link_admin(request, link_row):
                raise ValueError(f"{name} is kept to testers only right now. Only an admin can use this connect link for it.")
            _throttle("connect-link:" + str(link_row.get("id") or ""), 60, 600)
            with ctx.as_user(link_row["user"]):
                if platform == "youtube":
                    pending = accounts.youtube_prepare_grant(code, link_id=link_row["id"])
                    return _link_redirect(link_path, review=pending["pending_id"])
                acc = accounts.finish_code(platform, code)
                safe_acc = accounts._safe_account(acc)
            connect_links.record_accounts(link_row["id"], [safe_acc])
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            raw = str(e)
            if "has not been used in project" in raw or "SERVICE_DISABLED" in raw or "accessNotConfigured" in raw:
                print(f"{name} connect refused, its API is off for this app: {raw[:300]}", flush=True)
                return _link_redirect(link_path, error=f"{name} posting isn't switched on for this server's {name} app yet. Whoever runs Cut it by Ai With Atif needs to turn its API on in the platform's developer console.")
            return _link_redirect(link_path, error=f"{name} was not connected: {accounts._redact(safe.friendly(e, 360))}")
        return _link_redirect(link_path, connected=platform)
    if error or not code:
        why = "you cancelled" if error in ("access_denied",) or error_reason == "user_denied" else (error_description or error or "no sign-in code came back")
        return _back(connect_error=f"{name} was not connected: {why[:160]}.")
    try:
        _throttle("connect:" + ctx.uid(), 30, 600)
        if platform == "youtube":
            # Google/YouTube waits for explicit confirmation of the identity and channel(s) before saving anything.
            pending = accounts.connect_prepare_youtube(code, state)
            return _back(connect_review=pending["pending_id"])
        acc = accounts.connect_finish(platform, code, state)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raw = str(e)
        if "has not been used in project" in raw or "SERVICE_DISABLED" in raw or "accessNotConfigured" in raw:
            # a setting of the server's own app (the platform's API is switched off for it), not something the user can fix
            print(f"{name} connect refused, its API is off for this app: {raw[:300]}", flush=True)
            return _back(connect_error=f"{name} posting isn't switched on for this server's {name} app yet. "
                                       "Whoever runs Cut it by Ai With Atif needs to turn its API on in the platform's developer console.")
        return _back(connect_error=f"{name} was not connected: {safe.friendly(e, 420)}")
    return _back(connected=platform, name=acc["name"])


@app.get("/pub/{token}.mp4")
def public_clip(token: str):
    """A clip for a platform to fetch while posting it: one clip, one hour, signed (see accounts.clip_link)."""
    got = accounts.read_clip_link(token)
    if not got:
        raise HTTPException(404)
    uid, job_id, name = got
    with ctx.as_user(uid):
        job = jobs.get(job_id) if re.fullmatch(r"[\w\-]{8,60}", job_id) else None
        f = Path(job["dir"]) / "clips" / name if job else None
        if job and (not f or not f.is_file()):
            clip = next((c for c in job.get("clips") or [] if c.get("file") == name), None)
            if clip:
                f = drive.ensure_local(uid, job_id, clip["id"], name, job["dir"]) or f
    if not f or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f, media_type="video/mp4", headers={"Cache-Control": "private, no-store"})


# ---------------------------------------------------------------- where PeakCut keeps everything (Settings, Storage)
def _on_this_computer(request: Request) -> bool:
    """Is the person sitting at the computer PeakCut runs on? Only then can a folder window be opened for them."""
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost") and not config.env("PEAKCUT_TRUST_PROXY")


@app.get("/api/storage")
def storage_get(request: Request):
    from . import storage
    _admin(request)
    return storage.info(_on_this_computer(request))


@app.post("/api/storage/open")
def storage_open(request: Request):
    from . import storage
    _admin(request)
    if not _on_this_computer(request):
        raise HTTPException(400, "The folder can only be opened on the computer Cut it by Ai With Atif runs on.")
    try:
        storage.open_folder()
    except OSError as e:
        raise HTTPException(500, "Couldn't open the folder: " + safe.friendly(e, 200))
    return {"ok": True}


@app.post("/api/storage/pick")
def storage_pick(request: Request):
    from . import storage
    _admin(request)
    if not _on_this_computer(request):
        raise HTTPException(400, "Type the folder's path instead: a folder window can only be shown on the computer Cut it by Ai With Atif runs on.")
    return {"path": storage.pick_folder()}


@app.put("/api/storage")
def storage_put(request: Request, body: dict = Body(...)):
    from . import storage
    _admin(request)
    try:
        if body.get("cancel"):
            storage.cancel_change()
            return storage.info(_on_this_computer(request))
        storage.change(str(body.get("path") or ""), bool(body.get("move", True)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return storage.info(_on_this_computer(request))


@app.get("/api/drive")
def drive_get():
    """Google Drive storage status for the signed-in user (never a token)."""
    return drive.public_status()


@app.put("/api/drive")
def drive_put(body: dict = Body(...)):
    try:
        return drive.set_settings(patch=body)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/drive/sync")
def drive_sync(body: dict = Body(None)):
    """Save today's (or the given date's) clips and Excel report to Google Drive now."""
    _throttle("drivesync:" + ctx.uid(), 10, 60)
    body = body or {}
    try:
        return drive.sync_day(date=body.get("date") or None, force=bool(body.get("force", True)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Google Drive could not be reached just now: " + safe.friendly(e, 260))


@app.post("/api/drive/disconnect")
def drive_disconnect():
    drive.disconnect()
    return drive.public_status()


@app.get("/api/apps")
def apps_get(request: Request):
    _admin(request)
    return accounts.apps_public()


@app.put("/api/apps")
def apps_put(request: Request, body: dict = Body(...)):
    _admin(request)
    try:
        return accounts.save_app(str(body.get("platform", "")), body.get("client_id"), body.get("client_secret"),
                                 body.get("config_id"), body.get("open"))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/posts")
def add_posts(body: dict = Body(...)):
    job = jobs.get(str(body.get("job")))
    clip = next((c for c in job["clips"] if c["id"] == body.get("clip")), None) if job else None
    if not clip or clip.get("status") != "done":
        raise HTTPException(404, "That clip is not ready")
    try:
        made = posting.enqueue(job, clip, [str(a) for a in body.get("accounts", [])][:20], now=bool(body.get("now")), at=body.get("at"), day=body.get("day"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not made:
        raise HTTPException(400, "Nothing was queued. Pick at least one account this clip has not already gone to.")
    return {"queued": len(made), "paused": accounts.settings()["paused"]}


@app.get("/api/schedule")
def get_schedule(start: float, end: float):
    try:
        return posting.schedule(start, end)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/posts/{pid}/move")
def move_post(pid: str, body: dict = Body(...)):
    try:
        return posting.move(pid, body.get("at"))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/posts/{pid}/{action}")
def post_action(pid: str, action: str):
    try:
        {"cancel": posting.cancel, "retry": posting.retry, "now": posting.post_now}[action](pid)
    except KeyError:
        raise HTTPException(404)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.put("/api/posts/{pid}/schedule")
def post_schedule(pid: str, body: dict = Body(...)):
    try:
        posting.reschedule(pid, body.get("due_at"), body.get("expected_due_at"))
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/api/alerts/test")
def test_alert():
    if not alerts.configured():
        raise HTTPException(400, "Save a Discord webhook or Telegram details first.")
    auth_problem = None
    try:
        auth.throttle("alert:" + ctx.uid(), 10, 600)
    except auth.AuthError as e:
        auth_problem = str(e)
    if auth_problem:
        raise HTTPException(429, auth_problem)
    problems = alerts.send("Cut it by Ai With Atif: test message. Alerts are working.")
    if problems:
        raise HTTPException(400, "; ".join(problems))
    return {"ok": True}


# ================================================================ admin (only accounts marked as admin in the database)
# The gate above already answers "not found" to everyone else; each route checks again so neither can be forgotten.
def _uid_ok(uid: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]{6,40}", uid):
        raise HTTPException(404)
    return uid


@app.get("/api/admin/overview")
def admin_overview(request: Request):
    _admin(request)
    return admins.overview()


@app.get("/api/admin/users")
def admin_users(request: Request, q: str = "", show: str = "all", sort: str = "created_at", page: int = 1):
    _admin(request)
    return admins.user_list(q, show, sort, page)


@app.get("/api/admin/users/{uid}")
def admin_user(request: Request, uid: str):
    _admin(request)
    try:
        return admins.user_detail(_uid_ok(uid))
    except admins.Refused as e:
        raise HTTPException(e.status, str(e))


@app.post("/api/admin/users/{uid}/disabled")
def admin_disable(request: Request, uid: str, body: dict = Body(...)):
    me_ = _admin(request)
    try:
        return admins.set_disabled(me_, _uid_ok(uid), body.get("disabled"))
    except admins.Refused as e:
        raise HTTPException(e.status, str(e))


@app.post("/api/admin/users/{uid}/delete")
def admin_delete_user(request: Request, uid: str, body: dict = Body(...)):
    me_ = _admin(request)
    target = auth.get_user(_uid_ok(uid))
    if not target:
        raise HTTPException(404, "No such account")
    if target.id == me_.id:
        raise HTTPException(400, "You can't delete your own account from here.")
    if str(body.get("confirm") or "").strip().lower() != target.email.lower():
        raise HTTPException(400, "Type the account's email address exactly to confirm.")
    try:
        account.delete_account(target.id)
    except account.Busy as e:
        raise HTTPException(409, str(e))
    with db.engine.begin() as c:
        admins._log(c, me_.id, "delete", target.id, "account deleted")
    return {"ok": True}


def _wait_for_port(seconds: int = 40):
    """After an update the old PeakCut is still closing: wait until its address is free."""
    import socket
    until = time.time() + seconds
    while time.time() < until:
        s = socket.socket(socket.AF_INET6 if ":" in config.HOST else socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name != "nt":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((config.HOST, config.PORT))
            return
        except OSError:
            time.sleep(1)
        finally:
            s.close()


def main():
    if os.environ.pop("PEAKCUT_RESTARTING", ""):
        _wait_for_port()
    print(f"\n  Cut it by Ai With Atif is running:  {config.PUBLIC_URL}\n")
    if not config.ACCOUNTS and (config.HTTPS or config.HOST not in ("127.0.0.1", "localhost", "::1")):
        print("  Sign-in is off, so anyone who can reach this address can use Cut it by Ai With Atif and its AI key.\n"
              "  On a server other people can reach, set PEAKCUT_ACCOUNTS=1 in .env.\n", flush=True)
    # https served by PeakCut itself (PEAKCUT_SSL_CERT and PEAKCUT_SSL_KEY): Meta only accepts https sign-in return
    # addresses, so a copy without a web server in front needs it to connect Instagram. Servers usually get https
    # from the web server in front instead.
    try:
        from . import safety as _safety
        for _w in _safety.validate_config(check_db=False).get("warnings", []):
            print("  Config warning: " + _w, flush=True)
    except Exception:  # noqa: BLE001
        pass
    tls = {"ssl_certfile": config.SSL_CERT, "ssl_keyfile": config.SSL_KEY} if config.SSL_CERT and config.SSL_KEY else {}
    if config.env("PEAKCUT_AUTO_RELOAD") == "1":
        # restart by itself whenever the server code changes (pages in web/ never need a restart)
        uvicorn.run("studio.server:app", host=config.HOST, port=config.PORT, log_level="warning", backlog=4096, reload=True,
                    reload_dirs=[str(config.ROOT / "studio")], reload_includes=["*.py"],
                    proxy_headers=_trust_proxy(), forwarded_allow_ips=list(_PROXY_CIDRS), **tls)
        return
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning", backlog=4096,
                proxy_headers=_trust_proxy(), forwarded_allow_ips=list(_PROXY_CIDRS), **tls)


if __name__ == "__main__":
    main()
