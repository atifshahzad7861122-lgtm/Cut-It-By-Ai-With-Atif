"""Small real-browser check for the dashboard's Publish plans screen.

Starts a throwaway local server with temporary data, stand-in accounts, one publish plan
with eligible and skipped targets and one waiting approval request. Then opens
Settings > Publish plans in Playwright Chromium and checks what the page shows.
No real provider login, upload or post is made.
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


PORT = free_port()
BASE = f"http://127.0.0.1:{PORT}"
DATA = tempfile.mkdtemp(prefix="pc-plans-ui-")
ENV = os.environ.copy()
ENV.update({
    "PEAKCUT_DATA": DATA, "PEAKCUT_ACCOUNTS": "0", "PEAKCUT_PUBLIC_URL": BASE,
    "PEAKCUT_PORT": str(PORT), "PEAKCUT_HOST": "127.0.0.1",
    "PEAKCUT_TEST_MODE": "1", "PEAKCUT_PUBLISH_MODE": "blocked",
    "PEAKCUT_VERIFY_EMAIL": "0", "PEAKCUT_FETCH_MODEL": "0", "PEAKCUT_UPDATE_CHECK": "0",
    "PEAKCUT_DRIVE_SYNC": "0", "PEAKCUT_AGENT_ACCESS": "0", "DATABASE_URL": "",
    "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "GOOGLE_CLIENT_FILE": "",
    "PEAKCUT_IG_APP_ID": "", "PEAKCUT_IG_APP_SECRET": "", "PEAKCUT_IG_CONFIG_ID": "",
    "PEAKCUT_TIKTOK_CLIENT_KEY": "", "PEAKCUT_TIKTOK_CLIENT_SECRET": "",
    "PEAKCUT_TWITCH_CLIENT_ID": "", "PEAKCUT_TWITCH_CLIENT_SECRET": "",
    "PEAKCUT_TOKEN_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
})
os.environ.update({k: ENV[k] for k in (
    "PEAKCUT_DATA", "PEAKCUT_ACCOUNTS", "PEAKCUT_PUBLIC_URL", "PEAKCUT_PORT", "PEAKCUT_HOST",
    "PEAKCUT_TEST_MODE", "PEAKCUT_PUBLISH_MODE", "PEAKCUT_VERIFY_EMAIL", "PEAKCUT_FETCH_MODEL",
    "PEAKCUT_UPDATE_CHECK", "PEAKCUT_DRIVE_SYNC", "PEAKCUT_AGENT_ACCESS", "DATABASE_URL",
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_CLIENT_FILE", "PEAKCUT_IG_APP_ID",
    "PEAKCUT_IG_APP_SECRET", "PEAKCUT_IG_CONFIG_ID", "PEAKCUT_TIKTOK_CLIENT_KEY",
    "PEAKCUT_TIKTOK_CLIENT_SECRET", "PEAKCUT_TWITCH_CLIENT_ID", "PEAKCUT_TWITCH_CLIENT_SECRET",
    "PEAKCUT_TOKEN_KEY")})

from studio import accounts, auth, ctx, db, jobs, publish_plans  # noqa: E402

fails = []


def check(name, ok, got=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    if not ok:
        fails.append(name)


def seed() -> tuple:
    db.init()
    owner = auth.local_user()
    scopes = {
        "youtube": accounts.YT_SCOPES.split(),
        "instagram": accounts.IG_SCOPES.split(","),
        "tiktok": accounts.TT_SCOPES.split(","),
    }
    rows = [
        ("yt_ui1", "youtube", "UI YouTube", "@uiyt", {}),
        ("ig_ui1", "instagram", "UI Instagram", "@uiig", {}),
        ("tt_ui1", "tiktok", "UI TikTok Paused", "@uitt", {"paused": True}),
        ("tw_ui1", "twitch", "UI Twitch", "@uitw", {}),
    ]
    with ctx.as_user(owner.id):
        accounts.save_settings({"tour_done": True})
        for aid, platform, name, handle, extra in rows:
            sc = scopes.get(platform, ["user:read:email"])
            acc = {
                "id": aid, "platform": platform,
                "provider": "google" if platform == "youtube" else accounts.PROVIDER_NAMES.get(platform, platform),
                "provider_account_id": aid.split("_", 1)[-1], "name": name, "display_name": name,
                "handle": handle, "added": time.time(), "access_token": "tok-" + aid,
                "refresh_token": "ref-" + aid, "token": "tok-" + aid, "scopes": sc, "scope": " ".join(sc),
                "connection_status": "connected", "last_validated": time.time(),
                "expires": time.time() + 3600, "user_id": aid.split("_", 1)[-1],
            }
            acc.update(extra)
            accounts._put(acc)
        job = jobs.create({"type": "file", "path": "", "name": "ui-plan.mp4"}, {}, enqueue=False)
        jd = Path(job["dir"])
        (jd / "clips").mkdir(parents=True, exist_ok=True)
        (jd / "clips" / "ui-plan.mp4").write_bytes(b"fake video for publish plan screen check")
        clip = {"id": "ui_clip", "status": "done", "file": "ui-plan.mp4", "cover": "ui-plan.jpg",
                "title": "Browser check clip", "description": "Local check clip", "hashtags": ["check"],
                "hook": "Check", "start": 0, "end": 15, "score": 90, "made_at": time.time()}
        job["clips"], job["status"] = [clip], "done"
        jobs.save(job)
        plan = publish_plans.create_plan(job["id"], clip["id"], [r[0] for r in rows],
                                         requires_approval=True, visibility="private")
        asked = publish_plans.request_approval(plan["id"], note="Browser check note")
    db.engine.dispose()
    return plan["id"], asked["approval_id"]


def wait_for_server(log_path: Path):
    for _ in range(80):
        try:
            with urllib.request.urlopen(BASE + "/app", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001 - server is still starting
            time.sleep(0.25)
    tail = log_path.read_text(encoding="utf-8", errors="replace")[-1600:] if log_path.exists() else ""
    print("Server did not start. Log tail:\n" + tail)
    return False


def dismiss_popups(page):
    """Close the once-per-release What's new or Update ready dialog if it opened over the page."""
    for _ in range(3):
        if not page.locator("#formdlg[open]").count():
            return
        dlg = page.locator("#formdlg[open]")
        text = dlg.inner_text()
        if "What's new" not in text and "Update ready" not in text:
            return
        btn = dlg.locator("button[value='later']")
        if not btn.count():
            btn = dlg.locator("button[value='ok']").last
        if not btn.count():
            return
        btn.click()
        page.wait_for_function("() => !document.querySelector('#formdlg[open]')", timeout=5000)


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:  # noqa: BLE001
        print("SKIP: Playwright is not installed here:", e)
        return 2

    plan_id, approval_id = seed()
    log_path = Path(DATA, "server.log")
    log_file = log_path.open("w", encoding="utf-8")
    server = subprocess.Popen([sys.executable, "-m", "studio.server"], cwd=ROOT, env=ENV,
                              stdout=log_file, stderr=subprocess.STDOUT)
    try:
        if not wait_for_server(log_path):
            return 1
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            errors = []
            page.route("**/api/discover/**", lambda route: route.abort())
            page.on("console", lambda m: errors.append(m.text)
                    if m.type == "error" and "ERR_FAILED" not in m.text else None)
            page.on("pageerror", lambda e: errors.append(str(e)))

            page.goto(BASE + "/app/settings/plans", wait_until="domcontentloaded")
            page.wait_for_selector("#pp_detail", state="attached", timeout=30000)
            page.wait_for_timeout(1300)                 # let the once-per-release popup open
            dismiss_popups(page)
            if page.locator("#tour").count():
                page.locator("#tour [data-tour='close']").click()
                page.wait_for_selector("#tour", state="detached", timeout=10000)
            page.wait_for_selector("#pp_detail", state="visible", timeout=30000)
            dismiss_popups(page)

            head = page.locator("#setbody h2").first.inner_text()
            check("Publish plans settings screen opens", head == "Publish plans", head)
            active_tab = page.locator(".set-link.on").first.inner_text()
            check("Publish plans is the selected settings tab", "Publish plans" in active_tab, active_tab)

            plan_text = page.locator(".pp-plan").first.inner_text()
            check("plan list shows the plan title and waiting state",
                  "Browser check clip" in plan_text and "Waiting for approval" in plan_text, plan_text)
            check("plan list shows target and skipped counts",
                  "2 targets" in plan_text and "2 skipped" in plan_text, plan_text)

            check("detail is open for the plan",
                  page.locator("#pp_detail").get_attribute("data-plan-id") == plan_id)
            target_ids = page.locator("#pp_targets .pp-target").evaluate_all(
                "els => els.map(e => e.dataset.accountId)")
            check("eligible targets show YouTube and Instagram",
                  target_ids == ["yt_ui1", "ig_ui1"], target_ids)
            skip_codes = page.locator("#pp_skips .pp-skip").evaluate_all(
                "els => els.map(e => e.dataset.reasonCode)")
            check("skipped targets show paused and unsupported reasons",
                  skip_codes == ["ACCOUNT_PAUSED", "UNSUPPORTED_PLATFORM"], skip_codes)
            skip_text = page.locator("#pp_skips").inner_text()
            check("skipped reasons are written in plain words",
                  "This account is paused." in skip_text
                  and "This platform does not accept video uploads." in skip_text, skip_text)

            approval_text = page.locator("#pp_approval").inner_text()
            check("approval shows the waiting state, request id and note",
                  approval_id in approval_text and "Waiting for your approval" in approval_text
                  and "Browser check note" in approval_text and "cannot be posted yet" in approval_text,
                  approval_text)

            stats_text = page.locator(".pp-grid").inner_text()
            check("execution counts show 4 total, 2 eligible, 2 skipped, 0 successful and 0 failed",
                  all(x in stats_text for x in ("4", "Total targets", "2", "Eligible", "Skipped",
                                                 "Successful", "Failed")), stats_text)
            jobs_text = page.locator("#pp_jobs").inner_text()
            check("posting results say nothing is queued yet",
                  "No post has been queued from this plan yet." in jobs_text, jobs_text)

            dismiss_popups(page)
            page.locator("[data-act='ppcheck']").click()
            page.wait_for_function(
                "() => [...document.querySelectorAll('.toast')].some(t => t.innerText.includes('Plan checked again.'))",
                timeout=15000)
            page.wait_for_selector("#pp_detail", state="visible", timeout=15000)
            check("Check again refreshes the plan without errors",
                  page.locator("#pp_detail").get_attribute("data-state") == "awaiting_approval")
            check("no browser console or page errors", not errors, errors)
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
        log_file.close()

    if fails:
        print(f"FAILED {len(fails)} check(s)")
        return 1
    print("ALL PASSED")
    return 0


if __name__ == "__main__":
    code = main()
    shutil.rmtree(DATA, ignore_errors=True)
    raise SystemExit(code)
