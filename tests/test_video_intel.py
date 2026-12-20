"""Video and clip intelligence (Phase 4): a record for each video and each clip says what it is and how sure PeakCut
is about it. Certainty is kept apart from readiness: a clip nobody checked is not called a pass. Runs against the
code directly with an empty data folder, made-up jobs and no network."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-vid-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import auth, ctx, db, server, video_intel as vi  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = 1_765_000_000.0
JID = "20261214-120000-abcdef1234"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def folder(words) -> str:
    d = tempfile.mkdtemp(prefix="pc-job-")
    if words is not None:
        Path(d, "words.json").write_text(json.dumps(words), encoding="utf-8")
    return d


WORDS = [{"w": "hello", "s": 11.0, "e": 11.3}, {"w": "there", "s": 11.4, "e": 11.7},
         {"w": "watch", "s": 12.0, "e": 12.3}, {"w": "this", "s": 12.4, "e": 12.7}]
OK_CLIP = {"id": "clip01", "start": 10.0, "end": 40.0, "score": 88, "reason": "Viewers replayed this moment.",
           "hook": "WAIT FOR IT", "title": "The moment it broke", "status": "done", "version": 2, "checks": [],
           "heard": {"a": 10.0, "b": 40.0, "lang": "en", "words": [{"w": "hello", "s": 11.0, "e": 11.3}]},
           "posts": {"acc1": {"status": "posted", "url": "https://example.invalid/p/1"}}, "made_at": NOW - 30}
WARN_CLIP = {"id": "clip02", "start": 8.0, "end": 38.0, "score": 92, "reason": "It was funny.",
             "hook": "NO WAY", "title": "He did not expect that", "status": "done", "version": 1,
             "checks": [{"code": "quiet", "text": "The sound is very quiet. Check the clip has the voice in it."}]}
FAIL_CLIP = {"id": "clip03", "start": 200.0, "end": 230.0, "score": 80, "reason": "It was the best part.",
             "hook": "GONE", "title": "The missing moment", "status": "error", "version": 0,
             "error": "The original video is no longer kept."}
NO_CHECK_CLIP = {"id": "clip04", "start": 300.0, "end": 330.0, "score": 70, "reason": "A good answer.",
                 "hook": "THE ANSWER", "title": "He answered", "status": "done", "version": 1}


def job(**over):
    return {"id": JID, "user": USER, "kind": "video", "creator": "", "dir": folder(WORDS), "created": NOW - 60,
            "source": {"type": "url", "name": "A long stream", "url": "https://example.invalid/v"},
            "options": {"lang": "en"}, "status": "done", "stage": "Done", "progress": 1.0,
            "title": "A long stream", "uploader": "Someone", "duration": 3600, "campaign": "bigcamp",
            "clips": [OK_CLIP, WARN_CLIP, FAIL_CLIP, NO_CHECK_CLIP], "error": None,
            "ai": {"model": "a model", "tokens": 1234}, **over}


J = job()
V = vi.from_job(J, now=NOW)
CLIPS = {r["id"]: r for r in V["clips"]["records"]}
ok, warn, failed, unchecked = CLIPS["clip01"], CLIPS["clip02"], CLIPS["clip03"], CLIPS["clip04"]

# ---- a video record says what it is
check("a video record names its kind and source",
      (V["kind"], V["source"]["type"], V["source"]["url"]), ("video", "url", "https://example.invalid/v"))
check("it says its streamer and campaign", (V["creator"], V["campaign"]), ("", "bigcamp"))
check("it says its length and speech", (V["duration"], V["transcript"]["words"]), (3600.0, 4))
check("it says what the AI did", (V["ai"]["used"], V["ai"]["tokens"]), (True, 1234))
check("it counts the clips", (V["clips"]["total"], V["clips"]["done"], V["clips"]["failed"]), (4, 3, 1))
check("it has a readiness score and a band", (isinstance(V["score"], float), V["band"]), (True, "needs a look"))
check("one set of band names is used for videos and clips",
      {V["band"]} | {x["band"] for x in V["clips"]["records"]}, lambda s: s <= {"ready", "needs a look", "not ready"})
check("a clip nobody checked is not called ready", unchecked["band"], "needs a look")
check("it says how sure it is", V["certainty"]["confidence"], lambda f: 0 < f <= 1)
check("the date it was checked is on it", (V["last_checked"], V["last_checked_text"][-1:]), (NOW, "Z"))
check("it names the failed clip as an issue", V["issues"], lambda xs: any("failed" in x for x in xs))

# ---- no server path or private file goes into an answer
check("no server path in the record", J["dir"].replace("\\", "/") not in json.dumps(V, default=str), True)
check("no path keys in the record", [k for k in ("dir", "source_path", "src") if k in json.dumps(V)[:2000]], [])

# ---- a clip record says what it is
check("a clip record names its video and clip", (ok["kind"], ok["job_id"], ok["id"]), ("clip", JID, "clip01"))
check("it says its heading, title and length",
      (ok["title"], ok["heading"], ok["seconds"]), ("The moment it broke", "WAIT FOR IT", 30.0))
check("it says what is said in it", ok["said"], "hello")
check("it says how it was chosen and why", (ok["chosen"], ok["reason"]), ("AI", "Viewers replayed this moment."))
check("it says where it was posted", (ok["posts"]["posted"], ok["posts"]["accounts"][0]["status"]), (1, "posted"))
check("words come from the transcript when the AI did not listen", warn["said"], "hello there watch this")
check("a missing check is said as an unknown, not a pass", unchecked["quality"]["checked"], False)
check("...and it is named", unchecked["unknowns"], lambda us: any("not checked" in u for u in us))
check("a warning is carried through", warn["quality"]["problems"],
      ["The sound is very quiet. Check the clip has the voice in it."])
check("a failed clip says why", failed["unknowns"], lambda us: any("no longer kept" in u for u in us))

# ---- readiness and certainty move for the right reasons
check("a clean, checked, posted clip is ready", (ok["band"], ok["score"]), ("ready", 97.0))
check("a warning lowers the score and needs a look", (warn["score"] < ok["score"], warn["band"]), (True, "needs a look"))
check("a failed clip is not ready", (failed["band"], failed["score_parts"]["readiness"]), ("not ready", 0.0))
check("an unchecked clip loses half the quality points", unchecked["score_parts"]["quality"], 12.0)
check("every score is 0 to 100", all(0 <= x["score"] <= 100 for x in CLIPS.values()), True)
check("its parts add up", round(sum(ok["score_parts"].values()), 1), ok["score"])
check("a clip the AI heard is surer than one it did not", ok["certainty"]["confidence"] > warn["certainty"]["confidence"], True)
check("nothing is called sure without proof", failed["certainty"]["confidence"], lambda f: f < 0.5)
check("a clip the AI heard says so as a fact", (ok["heard_by_ai"], warn["heard_by_ai"]), (True, False))
check("the video counts the clips the AI heard", V["transcript"]["clips_listened"], 1)
check("the video says it did not hear every clip", V["transcript"]["ai_listened"], False)
check("...and says so when it heard every one", vi.from_job(job(clips=[OK_CLIP]), now=NOW)["transcript"]["ai_listened"], True)
check("a clip with a listening error is not counted as heard",
      vi.from_clip(job(), {**OK_CLIP, "listen_error": "the AI did not answer"}, now=NOW)["heard_by_ai"], False)
check("every clip has a next thing to do", [vi._todo(x) for x in (ok, failed, unchecked)],
      ["post it", "make it again, or delete it", "check its sound and picture before posting"])
check("...and a warning is the first thing to do", vi._todo(warn), lambda s: s.startswith("listen to it"))

# ---- a video with nothing in it is honest about it
empty = vi.from_job(job(id="20261214-130000-ffffffffff", dir=folder(None), clips=[], status="queued", ai={},
                        source={"type": "file", "name": "my-clip.mp4"}), now=NOW)
check("a video with no clips has no score", (empty["score"], empty["band"]), (None, "empty"))
check("a video with no speech says so", empty["unknowns"], lambda us: any("speech was not written down" in u for u in us))
check("no AI on it says so", empty["unknowns"], lambda us: any("no AI was used" in u for u in us))

# ---- only the first clips are shown, and it says so
many = vi.from_job(job(clips=[{**OK_CLIP, "id": f"clip{i:02d}"} for i in range(1, 26)]), now=NOW)
check("at most 20 clips are shown", len(many["clips"]["records"]), 20)
check("...and it says the rest are not shown", many["unknowns"], lambda us: any("only the first 20" in u for u in us))

# ---- the records are written down, and the first check is kept
with ctx.as_user(USER):
    check("the video and its clips are saved", vi.save([V] + V["clips"]["records"]), 5)
    kept = {x["key"]: x for x in vi.saved()}
    check("the saved record says what it is and when it was checked",
          (kept[V["key"]]["kind"], kept[ok["key"]]["kind"], kept[V["key"]]["last_checked"]), ("video", "clip", NOW))
    check("the saved record keeps the whole answer", kept[ok["key"]]["record"]["score_parts"], ok["score_parts"])
    first = kept[V["key"]]["first_seen"]
    vi.save([V])
    check("checking again keeps the first-seen date", [x for x in vi.saved() if x["key"] == V["key"]][0]["first_seen"], first)

# ---- one call: every video, newest first, and one video on its own
OLDER = job(id="20261213-100000-9999999999", created=NOW - 90000, title="An older video", clips=[])
vi.jobs.list_jobs = lambda: [OLDER, J]
vi.jobs.get = lambda jid: {"older": OLDER, "new": J}.get(jid)
with ctx.as_user(USER):
    out = vi.evaluate(now=NOW)
    check("every video is there, newest first", [v["id"] for v in out["videos"]], [J["id"], OLDER["id"]])
    check("nothing went wrong", out["problem"], "")
    check("the answer says what it is", "unknown, not a pass", lambda s: s in out["note"])
    check("one video on its own", [v["id"] for v in vi.evaluate(job_id="new", now=NOW)["videos"]], [J["id"]])
    check("a limit is respected", len(vi.evaluate(limit=1, now=NOW)["videos"]), 1)
    try:
        vi.evaluate(job_id="missing", now=NOW)
        missing = "no error"
    except LookupError:
        missing = "not found"
    check("a video that is not there is not found", missing, "not found")

    # ---- the shortlist: what to post now, what needs a look, what failed
    plan = vi.strategy(top=2, now=NOW)
    check("the clean clip is ready to post", [p["clip_id"] for p in plan["ready"]], ["clip01"])
    check("each pick says what to do", plan["ready"][0]["what_to_do"], "post it")
    check("a clip with a warning needs a look, not a post", [p["clip_id"] for p in plan["needs_a_look"]],
          lambda ids: "clip02" in ids and "clip01" not in ids)
    check("a failed clip is listed as failed", [p["clip_id"] for p in plan["failed"]], ["clip03"])
    check("the shortlist says what it is not", "not a guarantee", lambda s: s in plan["limits"])

# ---- the same two answers on the agent door
r = c.post("/api/agents/tokens", json={"label": "A reviewer", "scopes": ["read"]}, headers=ORIGIN)
token = r.json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": token}).json()["tools"]}
check("the video tool is offered", tools.get("videos_evaluate", {}).get("permission"), "read")
check("the clip tool is offered", tools.get("clips_strategy", {}).get("permission"), "read")
check("neither changes anything",
      (tools["videos_evaluate"]["changes_something"], tools["clips_strategy"]["changes_something"]), (False, False))
check("the video tool says what it takes", sorted(tools["videos_evaluate"]["arguments"]), ["job_id", "limit"])


def agent(tool, args=None):
    return c.post("/api/agent/v1/call", json={"tool": tool, "args": args or {}}, headers={"X-Agent-Token": token})


got = agent("videos_evaluate", {"job_id": "new"})
check("an agent gets the video record", (got.status_code, got.json()["result"]["count"]), (200, 1))
check("...and its clips", got.json()["result"]["videos"][0]["clips"]["total"], 4)
check("an agent gets the shortlist", agent("clips_strategy", {"top": 2}).json()["result"]["ready"][0]["clip_id"], "clip01")
check("an argument the tool does not take is refused", agent("videos_evaluate", {"sort": "best"}).status_code, 400)
check("a video that is not there is not found", agent("videos_evaluate", {"job_id": "missing"}).status_code, 404)
check("the calls are written down", c.get("/api/agent/v1/runs", headers={"X-Agent-Token": token}).json()["runs"],
      lambda rows: any(x["tool"] == "clips_strategy" for x in rows))

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All video intelligence checks passed.")
