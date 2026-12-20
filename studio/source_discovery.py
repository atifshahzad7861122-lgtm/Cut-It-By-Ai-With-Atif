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
import re
import time
from urllib.parse import parse_qs, urlparse

from . import campaign_intel, creators, jobs, media

MAX_URL = 300
MAX_LINKS_PER_CAMPAIGN = 20
MAX_CANDIDATES = 50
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


def _candidate(camp: dict, info: dict, origin: str, snippet: str, job_map: dict, campaigns_by_url: dict) -> dict:
    canonical = info["canonical_url"]
    urls = campaigns_by_url.get(canonical, [])
    others = [x["title"] for x in urls if x["key"] != camp["key"]]
    job = (job_map.get(canonical) or [None])[0]
    duplicate = {"is_duplicate": bool(job), "job_id": (job or {}).get("job_id") or "",
                 "job_title": (job or {}).get("title") or "", "job_status": (job or {}).get("status") or "",
                 "in_campaigns": others}
    if origin == "creator":
        rights_plain = "A streamer saved in PeakCut. Confirm the campaign allows clips from this channel."
    elif origin == "job":
        rights_plain = "Already in your videos. PeakCut has not checked who owns it."
    else:
        rights_plain = "The campaign brief links this. A link is not permission to reuse it."
    if job:
        rec_text = f"Already in your videos: reuse that video ({job.get('job_id')}) instead of adding the link again."
    elif others:
        rec_text = "Also linked by another saved campaign: check that each campaign allows this source."
    else:
        rec_text = "Confirm you may reuse this source, then add the link in PeakCut."
    unknowns = ["Reuse rights are not confirmed. PeakCut does not give legal advice."]
    if not job:
        unknowns.append("The link was not opened, so its title, length and live state are not known yet.")
    return {"key": "source:" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:16],
            "url": canonical, "canonical_url": canonical, "platform": info["platform"], "kind": info["kind"],
            "label": info["label"], "campaign_key": camp["key"], "campaign_title": camp["title"],
            "origin": origin, "source_text": snippet,
            "rights": {"state": "needs_confirmation", "confirmed": False, "can_use": False, "plain": rights_plain},
            "duplicate": duplicate, "recommendation": rec_text, "unknowns": unknowns}


def discover(campaign_key: str = "", limit: int = 20, campaigns_limit: int = 5, now: float = None) -> dict:
    """Find candidate sources for one campaign, or for the best saved campaigns when no key is given.

    Read only: links are listed with their rights guard and duplicate check. Nothing is opened, downloaded,
    started, joined or published.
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
    all_campaigns = _campaigns()
    if key:
        chosen = [c for c in all_campaigns if key in (c["key"], c["mine_key"], c["id"])]
        if not chosen:
            raise LookupError(key)
        chosen = chosen[:1]
    else:
        chosen = sorted(all_campaigns, key=lambda c: (-(c.get("score") or 0), c["title"].lower()))[:campaigns_limit]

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
            add(_candidate(camp, row, "brief", row.get("snippet") or "", job_map, campaigns_by_url))
        mine_key = camp.get("mine_key") or ""
        if mine_key:
            # Existing videos made for this campaign are sources too, and show as already used.
            for info, rec in job_rows:
                if rec["campaign"] == mine_key:
                    add(_candidate(camp, info, "job", "", job_map, campaigns_by_url))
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
                                       job_map, campaigns_by_url))

    candidates.sort(key=lambda x: (x["duplicate"]["is_duplicate"], x["origin"] != "brief", x["campaign_title"].lower(),
                                   x["url"]))
    candidates = candidates[:limit]
    duplicates = sum(1 for x in candidates if x["duplicate"]["is_duplicate"])
    return {"checked_at": now, "checked_at_text": _iso(now),
            "campaigns": [{"key": c["key"], "title": c["title"], "mine_key": c["mine_key"],
                           "score": c["score"], "brief_chars": len(c.get("brief") or "")} for c in chosen],
            "candidates": candidates,
            "ignored": ignored[:20],
            "summary": {"campaigns_checked": len(chosen), "candidates": len(candidates),
                        "new": len(candidates) - duplicates, "duplicates": duplicates,
                        "needs_rights_confirmation": sum(1 for x in candidates if not x["rights"]["can_use"]),
                        "ignored_links": len(ignored)},
            "problem": "; ".join(problems),
            "limits": "Discovery only lists links from saved campaign briefs, videos and streamers. It does not open "
                      "a link, check who owns it, download media, start a run, join a campaign or publish. Confirm "
                      "reuse rights yourself before using a source."}
