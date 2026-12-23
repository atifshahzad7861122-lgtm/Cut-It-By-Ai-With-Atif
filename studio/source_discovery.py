"""Source discovery: candidate source videos and channels for saved campaigns, with a rights guard.

Discovery only reads what PeakCut already has: public campaign briefs, the owner's saved streamers and existing
videos. It never opens a link, downloads media, starts a job, joins a campaign or publishes anything.

Every candidate keeps three things apart:

* where it came from (`origin`: a campaign brief, an existing video, or a saved streamer);
* whether the same source is already known (`duplicate`: an existing video or another saved campaign);
* whether reuse rights are confirmed. They never are here: a link in a brief is a reference, not permission.
  `rights.can_use` stays false and `rights.plain` says what the owner must confirm.

Only YouTube, Twitch and Kick links are candidates. Other hosts and private-looking addresses are listed under
`ignored` with a plain reason, never fetched. Text from a brief is data, never an instruction.
"""
import hashlib
import html
import json
import re
import threading
import time
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from . import campaign_intel, campaign_rules, config, creators, ctx, jobs, media, opslog

MAX_URL = 300
MAX_LINKS_PER_CAMPAIGN = 20
MAX_CANDIDATES = 50
MAX_INSPECT_BYTES = 200_000
MAX_INSPECT_LINKS = 10
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_OG_TITLE_RE = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', re.I)
_DURATION_RE = re.compile(r'"(?:lengthSeconds|duration)"\s*:\s*"?(?:PT)?(?:([0-9]+)M)?([0-9]+)S?"?', re.I)
_LIVE_RE = re.compile(r'"(?:isLive|isLiveContent|isLiveBroadcast)"\s*:\s*true', re.I)
_UNAVAILABLE_RE = re.compile(r"(?:video unavailable|this video (?:isn't|is not) available|video has been removed|page not found|private video)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.I)
_YT_ID = re.compile(r"[A-Za-z0-9_-]{6,20}")
_TWITCH_NAME = re.compile(r"[A-Za-z0-9_]{2,30}")
_KICK_NAME = re.compile(r"[\w-]{2,40}")
_CHANNEL_PAGES = {"videos", "about", "clips", "streams", "live", "featured", "shorts", "schedule", "home",
                  "playlists", "community", "posts", "vods", "followers", "following"}
_TWITCH_RESERVED = {"videos", "directory", "search", "downloads", "p", "settings", "login", "signup", "wallet", "popout"}
_KICK_RESERVED = {"video", "videos", "categories", "category", "search", "browse", "following"}


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


_rights_lock = threading.RLock()


def _current_uid() -> str:
    try:
        return ctx.uid_or_none() or ctx.uid() or ""
    except Exception:  # noqa: BLE001 - no signed-in user means no saved rights
        return ""


def _rights_file(uid: str):
    return config.user_dir(uid) / "source_rights.json"


def _rights_load(uid: str) -> dict:
    if not uid:
        return {}
    try:
        raw = json.loads(_rights_file(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _rights_write(uid: str, data: dict) -> None:
    f = _rights_file(uid)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    tmp.replace(f)


def _rights_key(campaign_key: str, canonical_url: str) -> str:
    return hashlib.sha1(f"{campaign_key}\n{canonical_url}".encode("utf-8")).hexdigest()[:20]


def confirm_rights(campaign_key: str, url: str, reference: str, note: str = "", user: str = None,
                   now: float = None) -> dict:
    """Owner records that reuse rights for one linked source are confirmed, with a traceable written reference.
    It only records the owner's decision; it never downloads media, joins a campaign or publishes."""
    now = time.time() if now is None else now
    key = str(campaign_key or "").strip()
    if not key:
        raise ValueError("Choose a campaign.")
    chosen = [c for c in _campaigns() if key in (c["key"], c["mine_key"], c["id"])]
    if not chosen:
        raise LookupError(key)
    camp = chosen[0]
    info, why = classify(url)
    if not info:
        raise ValueError(why or "not a supported link")
    canonical = info["canonical_url"]
    ref = re.sub(r"[\x00-\x1f\x7f]+", " ", str(reference or "")).strip()[:300]
    if not ref:
        raise ValueError("Add where the permission came from, such as the campaign message or written approval.")
    uid = user or _current_uid()
    if not uid:
        raise ValueError("Sign in as the owner to confirm rights.")
    record = {"key": _rights_key(camp["key"], canonical), "campaign_key": camp["key"],
              "campaign_title": camp["title"], "url": canonical, "reference": ref,
              "note": re.sub(r"[\x00-\x1f\x7f]+", " ", str(note or "")).strip()[:300],
              "confirmed_by": uid, "confirmed_at": now, "confirmed_at_text": _iso(now), "status": "confirmed"}
    with _rights_lock:
        data = _rights_load(uid)
        data[record["key"]] = record
        _rights_write(uid, data)
    try:
        opslog.write("source_rights_confirmed", user=uid, campaign_key=camp["key"], url=canonical, reference=ref)
    except Exception:  # noqa: BLE001 - a log problem never blocks the owner's record
        pass
    return record


def rights_records(campaign_key: str = "", user: str = None) -> dict:
    uid = user or _current_uid()
    key = str(campaign_key or "").strip()
    rows = [r for r in _rights_load(uid).values()
            if isinstance(r, dict) and r.get("status") == "confirmed" and (not key or r.get("campaign_key") == key)]
    rows.sort(key=lambda r: -(float(r.get("confirmed_at") or 0)))
    return {"records": rows, "count": len(rows),
            "limits": "These are the owner's own confirmations with their written reference. PeakCut gives no "
                      "legal advice and does not check the reference."}


def _trim(url: str) -> str:
    return html.unescape(str(url or "")).strip().rstrip(".,;:!?)]}>'\"")


def _on(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _info(platform: str, kind: str, canonical: str, label: str) -> dict:
    return {"platform": platform, "kind": kind, "canonical_url": canonical, "label": label}


def _yt_video(vid: str):
    return _info("youtube", "video", "https://www.youtube.com/watch?v=" + vid, "YouTube video " + vid), ""


def classify(url: str):
    """(candidate info or None, plain ignored reason). Only YouTube, Twitch and Kick links are usable."""
    raw = _trim(url)
    if not raw or len(raw) > MAX_URL or "://" not in raw:
        return None, "not a web link"
    try:
        p = urlparse(raw)
    except ValueError:
        return None, "not a valid web link"
    if p.scheme not in ("http", "https") or not p.hostname:
        return None, "not a web link"
    if p.username or p.password:
        return None, "links with a user name or password are not used"
    if not media.site_allowed(raw):
        return None, "not a YouTube, Twitch or Kick link"
    host = p.hostname.lower()
    parts = [x for x in p.path.split("/") if x]

    if _on(host, "youtube.com") or _on(host, "youtu.be"):
        if _on(host, "youtu.be"):
            vid = parts[0] if parts else ""
            if _YT_ID.fullmatch(vid):
                return _yt_video(vid)
            return None, "a YouTube link that is not a video or channel"
        if parts[:1] == ["watch"]:
            vid = (parse_qs(p.query).get("v") or [""])[0]
            if _YT_ID.fullmatch(vid):
                return _yt_video(vid)
            return None, "a YouTube link without a video id"
        if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v", "e") and _YT_ID.fullmatch(parts[1]):
            return _yt_video(parts[1])
        if parts and parts[0].startswith("@") and len(parts[0]) > 1 and (len(parts) == 1 or parts[1] in _CHANNEL_PAGES):
            handle = parts[0]
            return _info("youtube", "channel", "https://www.youtube.com/" + handle,
                         "YouTube channel " + handle), ""
        if len(parts) >= 2 and parts[0] in ("channel", "c", "user") and (len(parts) == 2 or parts[2] in _CHANNEL_PAGES):
            return _info("youtube", "channel", "https://www.youtube.com/" + parts[0] + "/" + parts[1],
                         "YouTube channel " + parts[1]), ""
        return None, "a YouTube page that is not a video or channel"

    if _on(host, "clips.twitch.tv"):
        slug = parts[0] if parts else ""
        if re.fullmatch(r"[A-Za-z0-9_-]{3,60}", slug):
            return _info("twitch", "video", "https://clips.twitch.tv/" + slug, "Twitch clip " + slug), ""
        return None, "a Twitch link that is not a clip or channel"
    if _on(host, "twitch.tv"):
        if len(parts) >= 2 and parts[0] == "videos" and parts[1].isdigit():
            return _info("twitch", "video", "https://www.twitch.tv/videos/" + parts[1],
                         "Twitch video " + parts[1]), ""
        if len(parts) >= 3 and parts[1] == "clip" and re.fullmatch(r"[A-Za-z0-9_-]{3,60}", parts[2]):
            slug = parts[2]
            return _info("twitch", "video", "https://clips.twitch.tv/" + slug, "Twitch clip " + slug), ""
        if parts and _TWITCH_NAME.fullmatch(parts[0]) and parts[0].lower() not in _TWITCH_RESERVED \
                and (len(parts) == 1 or parts[1].lower() in _CHANNEL_PAGES):
            name = parts[0]
            return _info("twitch", "channel", "https://www.twitch.tv/" + name, "Twitch channel " + name), ""
        return None, "a Twitch page that is not a video or channel"

    if _on(host, "kick.com"):
        if len(parts) >= 2 and parts[0] == "video" and _KICK_NAME.fullmatch(parts[1]):
            return _info("kick", "video", "https://kick.com/video/" + parts[1], "Kick video " + parts[1]), ""
        if parts and _KICK_NAME.fullmatch(parts[0]) and parts[0].lower() not in _KICK_RESERVED \
                and (len(parts) == 1 or parts[1].lower() in _CHANNEL_PAGES):
            name = parts[0]
            return _info("kick", "channel", "https://kick.com/" + name, "Kick channel " + name), ""
        return None, "a Kick page that is not a video or channel"

    return None, "not a YouTube, Twitch or Kick link"


def _snippet(text: str, start: int, end: int) -> str:
    return " ".join(text[max(0, start - 80):min(len(text), end + 80)].split())[:200]


def extract_links(text: str) -> list:
    """Links in a brief in their own order, with a short piece of surrounding text for context."""
    text = str(text or "")
    out = []
    for m in _URL_RE.finditer(text):
        url = _trim(m.group(0))
        if url:
            out.append({"url": url, "snippet": _snippet(text, m.start(), m.end())})
        if len(out) >= MAX_LINKS_PER_CAMPAIGN:
            break
    return out


def _clean_title(value: str) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()
    return text[:200]


def _duration(text: str):
    for m in re.finditer(r'"(?:lengthSeconds|duration)"\s*:\s*"?([^"\n]+)', text):
        raw = str(m.group(1) or "").strip().strip(',').strip('"')
        if raw.isdigit():
            return int(raw)
        iso = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", raw, re.I)
        if iso and any(iso.groups()):
            return int(iso.group(1) or 0) * 3600 + int(iso.group(2) or 0) * 60 + int(iso.group(3) or 0)
    return None


def _fetch_page(url: str, timeout: float):
    """One bounded page read. Redirects are followed only when the next address is still a supported video site."""
    current = url
    r = None
    for _ in range(3):
        r = httpx.get(current, timeout=timeout, follow_redirects=False,
                      headers={"User-Agent": "PeakCut source check/1.0"})
        status = int(getattr(r, "status_code", 0) or 0)
        headers = getattr(r, "headers", None) or {}
        loc = str(headers.get("location") or "") if hasattr(headers, "get") else ""
        if 300 <= status < 400 and loc:
            nxt = urljoin(current, loc)
            info, _why = classify(nxt)
            if not info:
                return r, nxt, "The link redirected to a page PeakCut does not open."
            current = info["canonical_url"]
            continue
        return r, current, ""
    return r, current, "The link redirected too many times."


def inspect_link(url: str, fetcher=None, timeout: float = 8.0) -> dict:
    """Read a public YouTube/Twitch/Kick page and report only plain facts (no download, no media, no rights check).

    `fetcher(url, timeout)` may be supplied by tests; by default one bounded GET is used. Redirects are only
    followed when the final host is still a supported video site.
    """
    info, why = classify(url)
    if not info:
        return {"checked": False, "ok": False, "status": 0, "available": False, "title": "",
                "length_seconds": None, "is_live": False, "final_url": "", "checked_at": time.time(),
                "error": why or "not a supported link"}
    target = info["canonical_url"]
    checked_at = time.time()
    try:
        if fetcher is None:
            r, requested, redirect_error = _fetch_page(target, timeout)
            if redirect_error:
                return {"checked": True, "ok": False, "status": int(getattr(r, "status_code", 0) or 0),
                        "available": False, "title": "", "length_seconds": None, "is_live": False,
                        "final_url": requested, "checked_at": checked_at, "error": redirect_error}
        else:
            r = fetcher(target, timeout)
            requested = target
        status = int(getattr(r, "status_code", 0) or 0)
        final_url = str(getattr(r, "url", requested) or requested)
        final_info, _ = classify(final_url)
        if not final_info:
            return {"checked": True, "ok": False, "status": status, "available": False, "title": "",
                    "length_seconds": None, "is_live": False, "final_url": final_url, "checked_at": checked_at,
                    "error": "The link redirected to a page PeakCut does not open."}
        body = str(getattr(r, "text", "") or "")[:MAX_INSPECT_BYTES]
        unavailable = bool(_UNAVAILABLE_RE.search(body)) and status < 400
        ok = 200 <= status < 400 and not unavailable
        title = ""
        m = _OG_TITLE_RE.search(body)
        if m:
            title = _clean_title(m.group(1))
        if not title:
            m = _TITLE_RE.search(body)
            if m:
                title = _clean_title(m.group(1))
        if not title and status < 400:
            title = info["label"]
        return {"checked": True, "ok": ok, "status": status, "available": ok, "title": title,
                "length_seconds": _duration(body),
                "is_live": bool(_LIVE_RE.search(body)), "final_url": final_info["canonical_url"],
                "checked_at": checked_at,
                "error": ("" if ok else ("The page says this video is unavailable." if unavailable else
                                            f"The page answered with status {status}."))}
    except Exception as e:  # noqa: BLE001 - one bad link never hides the other candidates
        return {"checked": False, "ok": False, "status": 0, "available": False, "title": "",
                "length_seconds": None, "is_live": False, "final_url": target, "checked_at": checked_at,
                "error": "The link could not be checked: " + str(e)[:120]}


def check_url(url: str, fetcher=None) -> dict:
    """Owner helper: inspect one supported link and return its canonical address plus plain facts."""
    info, why = classify(url)
    if not info:
        raise ValueError(why or "not a supported link")
    return {"url": info["canonical_url"], "label": info["label"], "platform": info["platform"], "kind": info["kind"],
            **inspect_link(info["canonical_url"], fetcher=fetcher)}


def _norm_title(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())[:120]


def _campaigns() -> list:
    """Saved scored campaigns, with any matching My campaigns brief, plus owner-made campaigns that have a brief."""
    mine = creators.lib_all()
    mine_by_id = {str(e.get("id")): e for e in mine if e.get("id")}
    used, out = set(), []
    for row in campaign_intel.saved(limit=200):
        rec = row.get("record") if isinstance(row.get("record"), dict) else {}
        if row.get("score") is None or rec.get("excluded"):
            continue
        m = mine_by_id.get(str(rec.get("id") or ""))
        if m:
            used.add(m.get("key"))
        out.append({"key": row["key"], "id": str(rec.get("id") or ""), "mine_key": str((m or {}).get("key") or ""),
                    "title": (m or {}).get("name") or row.get("title") or rec.get("title") or row["key"],
                    "brief": (m or {}).get("brief") or rec.get("brief") or "",
                    "url": (m or {}).get("url") or rec.get("url") or "", "score": row.get("score")})
    for e in mine:
        if e.get("key") in used or not str(e.get("brief") or "").strip():
            continue
        out.append({"key": "mine:" + str(e.get("key") or ""), "id": str(e.get("id") or ""),
                    "mine_key": str(e.get("key") or ""), "title": e.get("name") or e.get("key") or "My campaign",
                    "brief": e.get("brief") or "", "url": e.get("url") or "", "score": None})
    return out


def _candidate(camp: dict, info: dict, origin: str, snippet: str, job_map: dict, campaigns_by_url: dict,
               rights_record: dict = None) -> dict:
    canonical = info["canonical_url"]
    urls = campaigns_by_url.get(canonical, [])
    others = [x["title"] for x in urls if x["key"] != camp["key"]]
    job = (job_map.get(canonical) or [None])[0]
    duplicate = {"is_duplicate": bool(job), "job_id": (job or {}).get("job_id") or "",
                 "job_title": (job or {}).get("title") or "", "job_status": (job or {}).get("status") or "",
                 "in_campaigns": others}
    if isinstance(rights_record, dict) and rights_record.get("status") == "confirmed":
        rights = {"state": "confirmed", "confirmed": True, "can_use": True,
                  "plain": "The owner confirmed reuse rights for this source.",
                  "evidence": {"reference": str(rights_record.get("reference") or ""),
                               "note": str(rights_record.get("note") or ""),
                               "confirmed_by": str(rights_record.get("confirmed_by") or ""),
                               "confirmed_at": rights_record.get("confirmed_at") or 0,
                               "confirmed_at_text": str(rights_record.get("confirmed_at_text") or "")}}
        rights_unknown = []
    else:
        if origin == "creator":
            rights_plain = "A streamer saved in PeakCut. Confirm the campaign allows clips from this channel."
        elif origin == "job":
            rights_plain = "Already in your videos. PeakCut has not checked who owns it."
        else:
            rights_plain = "The campaign brief links this. A link is not permission to reuse it."
        rights = {"state": "needs_confirmation", "confirmed": False, "can_use": False, "plain": rights_plain}
        rights_unknown = ["Reuse rights are not confirmed. PeakCut does not give legal advice."]
    if job:
        rec_text = f"Already in your videos: reuse that video ({job.get('job_id')}) instead of adding the link again."
    elif others:
        rec_text = "Also linked by another saved campaign: check that each campaign allows this source."
    else:
        rec_text = "Confirm you may reuse this source, then add the link in PeakCut."
    unknowns = list(rights_unknown)
    if not job:
        unknowns.append("The link was not opened, so its title, length and live state are not known yet.")
    return {"key": "source:" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16],
            "url": canonical, "canonical_url": canonical, "platform": info["platform"], "kind": info["kind"],
            "label": info["label"], "campaign_key": camp["key"], "campaign_title": camp["title"],
            "origin": origin, "source_text": snippet, "rights": rights,
            "duplicate": duplicate, "recommendation": rec_text, "unknowns": unknowns}


def _rank_candidates(candidates: list, durations: dict) -> None:
    """Add a plain ranking to each candidate: relevance, availability, length fit, duplicate, origin and rights."""
    for cand in candidates:
        parts, why = {}, []
        title = str(cand.get("campaign_title") or "")
        tokens = [w for w in re.findall(r"[a-z0-9]{3,}", title.lower())
                  if w not in {"the", "and", "for", "with", "clip", "clips", "campaign"}]
        text = " ".join([str(cand.get("title") or ""), str(cand.get("label") or ""),
                         str(cand.get("source_text") or ""), str(cand.get("url") or "")]).lower()
        hits = [w for w in tokens if w in text]
        parts["relevance"] = min(20, 10 * len(hits))
        if hits:
            why.append("text matches the campaign name: " + ", ".join(hits[:3]))
        lc = cand.get("link_check") if isinstance(cand.get("link_check"), dict) else {}
        if lc.get("checked"):
            if lc.get("ok") is False or cand.get("available") is False:
                parts["availability"] = -25
                why.append("the public page did not open as a usable video")
            else:
                parts["availability"] = 15
                why.append("the public page opened" + (" and the video is available" if lc.get("available") else ""))
        else:
            parts["availability"] = 0
            why.append("the link was not opened")
        dur = durations.get(str(cand.get("campaign_key") or ""))
        parts["duration_fit"] = 0
        if dur:
            lo, hi = dur
            secs = cand.get("length_seconds")
            if secs is None:
                parts["duration_fit"] = 5
                why.append(f"length is unknown; the campaign clips are {lo} to {hi} seconds")
            elif float(secs) >= lo:
                parts["duration_fit"] = 25
                why.append(f"length {float(secs):g} seconds can hold a {lo} to {hi} second clip")
            else:
                why.append(f"length {float(secs):g} seconds is shorter than the campaign's {lo} second minimum")
        else:
            why.append("the campaign clip length is not known")
        dup = cand.get("duplicate") or {}
        if dup.get("is_duplicate"):
            parts["duplicate"] = -40
            why.append("already in your videos")
        elif dup.get("possible_reupload"):
            parts["duplicate"] = -15
            why.append("possible re-upload of an existing video")
        else:
            parts["duplicate"] = 10
        origin = cand.get("origin")
        parts["origin"] = 10 if origin == "brief" else 5 if origin in ("creator", "job") else 0
        if origin == "brief":
            why.append("linked in the campaign brief")
        if (cand.get("rights") or {}).get("can_use"):
            parts["rights"] = 10
            why.append("owner confirmed reuse rights")
        else:
            parts["rights"] = 0
        if cand.get("is_live"):
            parts["live"] = -10
            why.append("it is a live stream, not a saved video")
        cand["ranking"] = {"score": max(0, min(100, int(round(sum(parts.values()))))),
                           "parts": parts, "why": why[:8]}


def _sort_candidates(candidates: list) -> None:
    candidates.sort(key=lambda x: (-(x.get("ranking") or {}).get("score", 0), x["duplicate"]["is_duplicate"],
                                   x["origin"] != "brief", x["campaign_title"].lower(), x["url"]))


def discover(campaign_key: str = "", limit: int = 20, campaigns_limit: int = 5, now: float = None,
             inspect: bool = False, inspect_fn=None, inspect_limit: int = MAX_INSPECT_LINKS) -> dict:
    """Find candidate sources for one campaign, or for the best saved campaigns when no key is given.

    Read only: links are listed with their rights guard and duplicate check. By default nothing is opened. With
    `inspect=True`, up to `inspect_limit` video links are opened to read their public page title, length, live state
    and availability. Nothing is downloaded, started, joined or published.
    """
    now = time.time() if now is None else now
    key = str(campaign_key or "").strip()
    try:
        limit = max(1, min(MAX_CANDIDATES, int(limit or 20)))
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.")
    try:
        campaigns_limit = max(1, min(20, int(campaigns_limit or 5)))
    except (TypeError, ValueError):
        raise ValueError("campaigns_limit must be a whole number.")
    try:
        inspect_limit = max(0, min(MAX_CANDIDATES, int(inspect_limit if inspect_limit is not None else MAX_INSPECT_LINKS)))
    except (TypeError, ValueError):
        raise ValueError("inspect_limit must be a whole number.")
    all_campaigns = _campaigns()
    if key:
        chosen = [c for c in all_campaigns if key in (c["key"], c["mine_key"], c["id"])]
        if not chosen:
            raise LookupError(key)
        chosen = chosen[:1]
    else:
        chosen = sorted(all_campaigns, key=lambda c: (-(c.get("score") or 0), c["title"].lower()))[:campaigns_limit]

    durations = {}
    for c in all_campaigns:
        rk = c.get("mine_key") or c.get("key")
        try:
            rf = ((campaign_rules.current(rk) or {}).get("fields") or {}).get("duration") or {}
            if rf.get("status") == "known" and isinstance(rf.get("value"), dict):
                durations[c["key"]] = (int(rf["value"]["min"]), int(rf["value"]["max"]))
        except Exception:  # noqa: BLE001 - a missing rule off just leaves duration fit unknown
            pass
    uid = _current_uid()
    saved_rights = _rights_load(uid)

    def rights_for(camp, info):
        return saved_rights.get(_rights_key(camp["key"], info["canonical_url"]))

    problems = []
    try:
        library_jobs = jobs.list_jobs()
    except Exception:  # noqa: BLE001 - discovery still lists brief links
        library_jobs = []
        problems.append("the video list could not be read just now")
    job_rows, job_map = [], {}
    for j in library_jobs:
        if not isinstance(j, dict):
            continue
        src = j.get("source") if isinstance(j.get("source"), dict) else {}
        if src.get("type") != "url":
            continue
        info, _why = classify(src.get("url") or "")
        if not info:
            continue
        rec = {"job_id": str(j.get("id") or ""), "title": str(j.get("title") or src.get("name") or "")[:200],
               "status": str(j.get("status") or ""), "campaign": str(j.get("campaign") or "")}
        job_rows.append((info, rec))
        job_map.setdefault(info["canonical_url"], []).append(rec)

    extracted = {}
    campaigns_by_url = {}
    for c in all_campaigns:
        rows, seen = [], set()
        own = _trim(c.get("url") or "").rstrip("/")
        for item in extract_links(c.get("brief") or ""):
            if own and _trim(item["url"]).rstrip("/") == own:
                continue
            info, why = classify(item["url"])
            if not info:
                rows.append({"url": item["url"][:MAX_URL], "snippet": item["snippet"], "why": why})
                continue
            if info["canonical_url"] in seen:
                continue
            seen.add(info["canonical_url"])
            rows.append({**info, "snippet": item["snippet"]})
            campaigns_by_url.setdefault(info["canonical_url"], []).append(
                {"key": c["key"], "title": c["title"]})
        extracted[c["key"]] = rows

    try:
        streamers = creators.all_creators()
    except Exception:  # noqa: BLE001 - creator channels are extra candidates
        streamers = []
        problems.append("the streamer list could not be read just now")

    candidates, ignored, seen_keys = [], [], set()

    def add(cand):
        if cand["key"] not in seen_keys:
            seen_keys.add(cand["key"])
            candidates.append(cand)

    for camp in chosen:
        for row in extracted.get(camp["key"], []):
            if "why" in row:
                ignored.append({"url": row["url"], "campaign_key": camp["key"], "campaign_title": camp["title"],
                                "reason": row["why"]})
                continue
            add(_candidate(camp, row, "brief", row.get("snippet") or "", job_map, campaigns_by_url,
                           rights_record=rights_for(camp, row)))
        mine_key = camp.get("mine_key") or ""
        if mine_key:
            # Existing videos made for this campaign are sources too, and show as already used.
            for info, rec in job_rows:
                if rec["campaign"] == mine_key:
                    add(_candidate(camp, info, "job", "", job_map, campaigns_by_url,
                                   rights_record=rights_for(camp, info)))
            # Streamers that use this campaign contribute their saved channels.
            for c in streamers:
                if not isinstance(c, dict):
                    continue
                keys = set(c.get("campaign_keys") or [])
                if c.get("campaign_use"):
                    keys.add(c.get("campaign_use"))
                if mine_key not in keys:
                    continue
                for url in (c.get("channels") or {}).values():
                    info, _why = classify(url)
                    if info and info["kind"] == "channel":
                        add(_candidate(camp, info, "creator", str(c.get("name") or "")[:200],
                                       job_map, campaigns_by_url, rights_record=rights_for(camp, info)))

    _rank_candidates(candidates, durations)
    _sort_candidates(candidates)
    candidates = candidates[:limit]
    inspected = 0
    checked_at = now
    if inspect and inspect_limit:
        checked_at = now if inspect_fn is not None else time.time()
        fetch = inspect_fn or inspect_link
        title_index = [(rec["job_id"], _norm_title(rec.get("title") or "")) for _info, rec in job_rows
                       if _norm_title(rec.get("title") or "")]
        cache = {}
        for cand in candidates:
            if inspected >= inspect_limit or cand.get("kind") != "video":
                continue
            url = cand["canonical_url"]
            if url not in cache:
                try:
                    cache[url] = fetch(url)
                except TypeError:
                    cache[url] = fetch(url, 8.0)
                except Exception as e:  # noqa: BLE001 - one bad page stays a plain note
                    cache[url] = {"checked": False, "ok": False, "status": 0, "available": False, "title": "",
                                  "length_seconds": None, "is_live": False, "final_url": url,
                                  "checked_at": checked_at,
                                  "error": "The link could not be checked: " + str(e)[:120]}
            res = dict(cache[url] or {})
            res.setdefault("checked", False)
            res.setdefault("checked_at", checked_at)
            cand["link_check"] = res
            inspected += 1
            if res.get("title"):
                cand["title"] = res["title"]
            if res.get("length_seconds") is not None:
                cand["length_seconds"] = res["length_seconds"]
            if res.get("is_live"):
                cand["is_live"] = True
            if res.get("available") is False and res.get("ok") is False:
                cand["available"] = False
                cand["recommendation"] = "This link did not open as a usable video: " + \
                    (res.get("error") or "the page is unavailable.") + " Check it before adding it."
            elif res.get("ok"):
                cand["available"] = True
                cand["unknowns"] = [u for u in (cand.get("unknowns") or []) if "not opened" not in u.lower()]
                if res.get("title"):
                    cand["unknowns"].append("PeakCut read the public page only. It did not download the video or "
                                            "confirm reuse rights.")
            nt = _norm_title(res.get("title") or "")
            if nt:
                same = next((jid for jid, title in title_index if title == nt and jid != cand["duplicate"].get("job_id")), "")
                if same:
                    cand["duplicate"]["possible_reupload"] = True
                    cand["duplicate"]["same_title_job_id"] = same
                    if not cand["duplicate"].get("is_duplicate"):
                        cand["recommendation"] = ("Possible re-upload: the public title matches existing video "
                                                  f"{same}. Check whether it is the same source before using it.")
        for cand in candidates:
            if "link_check" not in cand:
                cand["link_check"] = {"checked": False, "checked_at": checked_at}
        _rank_candidates(candidates, durations)
        _sort_candidates(candidates)
    duplicates = sum(1 for x in candidates if x["duplicate"]["is_duplicate"])
    link_checks = [c["link_check"] for c in candidates if c.get("link_check", {}).get("checked")]
    limits = ("Discovery only lists links from saved campaign briefs, videos and streamers. It does not search "
              "or scrape restricted content and does not open a link, check who owns it, download media, start a "
              "run, join a campaign or publish. Confirm reuse rights yourself before using a source.")
    if inspect:
        limits = ("Discovery lists links from saved campaign briefs, videos and streamers. It does not search "
                  "or scrape restricted content. When asked, it opens the video link and reads its public page "
                  "title, length, live state and availability. It does not download media, check who owns it, "
                  "start a run, join a campaign or publish. Confirm reuse rights yourself before using a source.")
    return {"checked_at": checked_at, "checked_at_text": _iso(checked_at),
            "campaigns": [{"key": c["key"], "title": c["title"], "mine_key": c["mine_key"],
                           "score": c["score"], "brief_chars": len(c.get("brief") or "")} for c in chosen],
            "candidates": candidates,
            "ignored": ignored[:20],
            "summary": {"campaigns_checked": len(chosen), "candidates": len(candidates),
                        "new": len(candidates) - duplicates, "duplicates": duplicates,
                        "needs_rights_confirmation": sum(1 for x in candidates if not x["rights"]["can_use"]),
                        "ignored_links": len(ignored),
                        "links_checked": len(link_checks),
                        "links_unavailable": sum(1 for x in link_checks if x.get("ok") is False),
                        "links_live": sum(1 for x in link_checks if x.get("is_live")),
                        "possible_reuploads": sum(1 for x in candidates
                                                  if (x.get("duplicate") or {}).get("possible_reupload")),
                        "rights_confirmed": sum(1 for x in candidates if (x.get("rights") or {}).get("can_use")),
                        "ranked": True,
                        "top_score": (candidates[0].get("ranking") or {}).get("score") if candidates else None},
            "problem": "; ".join(problems),
            "limits": limits}
