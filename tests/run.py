"""Run the test suite against a throwaway copy of the app.

    python tests/run.py

Starts PeakCut on a spare port with an empty, temporary data folder, runs the tests against it, then stops it and
deletes the folder. Your real data and your running server are never touched. No AI key is needed: the tests cover accounts, permissions, limits and the queue, not clip quality."""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    """Pick a spare local port so two test runs do not fight over one fixed port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


PORT = int(os.environ.get("PEAKCUT_TEST_PORT") or _free_port())
BASE = f"http://127.0.0.1:{PORT}"


def main() -> int:
    data = Path(tempfile.mkdtemp(prefix="peakcut-test-"))
    env = {**os.environ, "PEAKCUT_DATA": str(data), "PEAKCUT_PORT": str(PORT), "PEAKCUT_PUBLIC_URL": BASE,
           "PEAKCUT_HOST": "127.0.0.1", "PEAKCUT_AUTO_RELOAD": "0", "DATABASE_URL": "",
           "PEAKCUT_ACCOUNTS": "1", "PEAKCUT_FETCH_MODEL": "0", "PEAKCUT_UPDATE_CHECK": "0",                   # these tests are about people signing in; tests/test_local.py covers the default
           "PEAKCUT_CAMPAIGN_REFRESH": "0",                                                                      # no background campaign fetch while tests run
           "PEAKCUT_DRIVE_SYNC": "0",                                                                           # no background Google Drive sync while tests run
           # nothing outside this machine is contacted: no AI, no email, no Google sign-in
           "PEAKCUT_SMTP_HOST": "", "PEAKCUT_VERIFY_EMAIL": "1",   # the tests cover the confirm-your-email rule
           "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "GOOGLE_CLIENT_FILE": "", "PYTHONUNBUFFERED": "1",
           "PEAKCUT_AI_KEY": "", "PEAKCUT_AI_KEY_FILE": "", "PEAKCUT_AI_MODELS": "",
           # a fixed test-only key, so throwaway data never touches this computer's Windows key store
           "PEAKCUT_TOKEN_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
           "PEAKCUT_UPLOAD_PART_MB": "5", "PEAKCUT_MAX_UPLOAD_MB": "64",
           # real publishing and Drive writes stay fail-closed; only patched test doubles may act
           "PEAKCUT_PUBLISH_MODE": "blocked", "PEAKCUT_DRY_RUN": "0", "PEAKCUT_TEST_MODE": "1"}
    log = data / "server.log"
    failed = []
    with log.open("w", encoding="utf-8") as out:
        # a stand-in AI: videos are only accepted with one set up, and nothing listens at this address
        stand_in = {"PEAKCUT_AI_PROVIDER": "ollama", "PEAKCUT_AI_MODELS": "test-model", "PEAKCUT_AI_BASE_URL": "http://127.0.0.1:9/v1"}
        server = subprocess.Popen([sys.executable, "-m", "studio.server"], cwd=ROOT, env={**env, **stand_in}, stdout=out, stderr=subprocess.STDOUT)
    try:
        for _ in range(90):
            try:
                urllib.request.urlopen(BASE + "/healthz", timeout=2)
                break
            except Exception:  # noqa: BLE001
                if server.poll() is not None:
                    print(log.read_text(encoding="utf-8", errors="replace")[-2000:])
                    return 1
                time.sleep(1)
        else:
            print("The test server did not start.")
            return 1
        runs = [("permissions", ["tests/test_permissions.py", BASE, str(ROOT), sys.executable]),
                ("abuse and limits", ["tests/test_abuse.py", BASE, str(ROOT)]),
                ("queue under load", ["tests/test_load_queue.py", str(ROOT)]),
                ("a day-long video in little memory", ["tests/test_longvideo.py"]),
                ("deleting and bulk actions", ["tests/test_delete.py"]),
                ("saving a video when Windows says busy", ["tests/test_jobsave.py"]),
                ("your own big text on the clips", ["tests/test_bigtext.py"]),
                ("hashtags made without an AI", ["tests/test_hashtags.py"]),
                ("big uploads in pieces", ["tests/test_upload_parts.py", BASE]),
                ("AI services", ["tests/test_ai.py"]),
                ("no sign-in, and the AI key from the dashboard", ["tests/test_local.py"]),
                ("agents: a token, what it may do, and one call per key", ["tests/test_agent_tools.py"]),
                ("campaigns: where each came from, and what is worth the work", ["tests/test_campaign_intel.py"]),
                ("source discovery: campaign links, rights guard and duplicates", ["tests/test_source_discovery.py"]),
                ("Google Drive storage and the daily Excel report", ["tests/test_drive.py"]),
                ("videos and clips: what each one is, and how sure PeakCut is", ["tests/test_video_intel.py"]),
                ("production: what will be made, and whether a clip may go out", ["tests/test_production.py"]),
                ("branding: profiles, text ideas and clip checks", ["tests/test_branding.py"]),
                ("publishing intelligence, learning, revenue evidence and operations", ["tests/test_phase56.py"]),
                ("approvals: an agent asks, the owner answers, a changed clip loses it", ["tests/test_approvals.py"]),
                ("publishing: nothing uploads without approval, and analytics report only facts", ["tests/test_publishing.py"]),
                ("agent control center: tokens, call log, approvals and analytics in the dashboard", ["tests/test_dashboard.py"]),
                ("in-app agent loop: stages, checkpoints, policy and self-check", ["tests/test_agentloop.py"]),
                ("Hindi and Urdu captions in Roman letters", ["tests/test_roman.py"]),
                ("turning captions off and back on", ["tests/test_captions.py"]),
                ("connecting YouTube, Instagram and TikTok", ["tests/test_connect.py"]),
                ("the new-version notice", ["tests/test_updates.py"]),
                ("no limits by default", ["tests/test_limits.py"]),
                ("captions never overlap, stuck clips, sentence endings", ["tests/test_stuck.py"]),
                ("ad breaks and frozen screens", ["tests/test_static.py"]),
                ("answers that are not quite right", ["tests/test_answer.py"]),
                ("waiting out AI rate limits", ["tests/test_retry.py"]),
                ("knowing which game a stream is", ["tests/test_games.py"]),
                ("finding the facecam in a gaming stream", ["tests/test_facecam.py"]),
                ("recording time: the buffer knows where each piece sits", ["tests/test_live_times.py"]),
                ("fresh installs: ffmpeg, the speech model, AI errors", ["tests/test_tools.py"]),
                ("the storage folder: full drive, open, move", ["tests/test_storage.py"]),
                ("security: visitor address, email addresses, Google sign-in, prompts", ["tests/test_hardening.py"]),
                ("long logs, the machine monitor, failed recordings, admin day totals", ["tests/test_robustness.py"]),
                ("speech models for other languages: Arabic, downloads, the second machine", ["tests/test_speech.py"]),
                ("post text: write again with AI, edit, post without re-making", ["tests/test_post_text.py"]),
                ("live recording stops and empty stream URLs", ["tests/test_live.py"]),
                ("deleting keeps what was not asked for; a stopped stream is skipped", ["tests/test_keep_on_delete.py"]),
                ("content schedule: by day, moved, posted now, owner only", ["tests/test_schedule.py"]),
                ("a campaign posts its clips by itself: score, gap, daily limit", ["tests/test_campaign_autopost.py"]),
                ("templates: ready-made and own, picked per video or streamer, old looks kept", ["tests/test_templates.py"]),
                ("Twitch ads are left out of recordings", ["tests/test_adskip.py"]),
                ("a YouTube post is posted once YouTube has processed it", ["tests/test_youtube_processing.py"]),
                ("caption language: picked per video or streamer, translated line by line in sync", ["tests/test_caption_lang.py"]),
                ("a style without captions or heading: never asked of the AI", ["tests/test_style_parts.py"]),
                ("YouTube limits wait instead of failing; videos gone from YouTube stop showing as posted", ["tests/test_yt_limits.py"]),
                ("video quality follows the style", ["tests/test_quality.py"]),
                ("the streamer's cam found by the AI on real frames, checked", ["tests/test_facecam_ai.py"]),
                ("admin account list, any size", ["tests/test_admin_users.py"]),
                ("feedback: seen on view, removable", ["tests/test_feedback.py"]),
                ("channel links and auto-record back-off", ["tests/test_channel_links.py"]),
                ("live always gives a clip, hand clips always titled", ["tests/test_live_floor.py"]),
                ("live now: find a streamer, clip 24/7", ["tests/test_discover.py"]),
                ("clip anyway when nothing was found", ["tests/test_clip_anyway.py"]),
                ("yt-dlp errors in plain words", ["tests/test_friendly_errors.py"]),
                ("JavaScript runtime for YouTube downloads: Node/Bun when present, safe fallback",
                 ["tests/test_media_runtimes.py"]),
                ("campaign brand kits: rules, provenance, approval, manual steps and clipper settings",
                 ["tests/test_brand_kits.py"]),
                ("owner-approved YouTube profile updates: official fields, scope, per-field approval and failures",
                 ["tests/test_profile_updates.py"]),
                ("multi-account OAuth, campaign-aware branding, bounded posting and reporting",
                 ["tests/test_multi_account.py"]),
                ("bulk connect links and multi-account management",
                 ["tests/test_bulk_connect.py"]),
                ("production accounts: safety modes, adapters, publish plans, emergency stop, agent tools",
                 ["tests/test_production_accounts.py"]),
                ("improvements: source checks, rules files, learning, warm-up, deployment, alerts",
                 ["tests/test_improvements.py"]),
                ("branding and readiness checklist", ["tests/test_readiness.py"]),
                ("beta verification: migration 0008, four-platform link, backup/restore, secret scan",
                 ["tests/test_beta_verification.py"]),
                ("live clips keep their footage while waiting", ["tests/test_live_buffer.py"]),
                ("the recorder service runs ffmpeg apart from the app", ["tests/test_recorder.py"]),
                ("a live recording carries on through an app restart", ["tests/test_recorder_restart.py"]),
                ("live recording without the recorder: drop, reconnect, end", ["tests/test_recorder_local.py"]),
                ("a restart carries the same recording on: clock, transcript, clips", ["tests/test_recorder_resume.py"]),
                ("campaign logo, tags and sentence titles", ["tests/test_campaign.py"]),
                ("campaigns to earn from, read from Content Rewards", ["tests/test_campaigns.py"]),
                ("each campaign's own result rules", ["tests/test_campaign_rules.py"]),
                ("YouTube keeps working when it refuses this server", ["tests/test_youtube_routes.py"]),
                ("cancelling a video while it is being made", ["tests/test_cancel.py"]),
                ("the speech machine starts fresh when its memory fills", ["tests/test_asr_worker.py"]),
                ("the AI hears each decided clip (Gemini only); chat speed on Kick too", ["tests/test_listen.py"]),
                ("live recording gets past the opening ad, and says when it is stuck", ["tests/test_live_recovery.py"]),
                ("test isolation: live database read before hard stop, dynamic ports and temp cleanup", ["tests/test_test_isolation.py"]),
                ("updating from an older PeakCut: everything is still there", ["tests/test_upgrade.py"]),
                ("the app icon and the updated message", ["tests/test_app_icon.py"]),
                ("no working AI key, no clipping", ["tests/test_need_key.py"]),
                ("hardware encoder fallback", ["tests/test_encoders.py"]),
                ("clip quality checks", ["tests/test_clipcheck.py"]),
                ("exact moments, YouTube heatmap and profanity clean", ["tests/test_moments.py"]),
                ("Whop campaigns integration and earnings", ["tests/test_whop.py"]),
                ("earnings: actual views, estimates, confirmed and paid", ["tests/test_earnings.py"]),
                ("one writer at a time for the publishing queue", ["tests/test_posts_single_instance.py"]),
                ("tokens and app secrets encrypted at rest", ["tests/test_token_crypto.py"]),
                ("SQLite foreign keys, and no SQLite pragma on PostgreSQL", ["tests/test_sqlite_fk.py"]),
                ("the shared disk budget and upload reservations", ["tests/test_storage_budget.py"]),
                ("safety guards, dry-run, structured errors/events, migrations, provenance and idempotency",
                 ["tests/test_phase1.py"]),
                ("production hardening: campaign rules, publish gate, security, recovery, backup/restore, report safety",
                 ["tests/test_production_hardening.py"]),
                ("bounded autonomy: discovery, rules, scoring, publish gate, Drive media, Excel report and learning",
                 ["tests/test_autonomy.py"]),
                ("Hermes supervisor: preflight, decision audit, account and rules reads, scope limits",
                 ["tests/test_supervisor.py"]),
                ("Pacific time on Windows, daylight saving included", ["tests/test_tz_windows.py"]),
                ("post queue: change schedule and keep the right order", ["tests/test_post_schedule.py"]),
                ("multi-stream studio watching and clipping", ["tests/test_multistream.py"]),
                ("neon split-screen layout and branding", ["tests/test_neon_features.py"]),
                ("split layout geometry and rendering", ["tests/test_split_layout.py"]),
                ("live YouTube chat spike detection", ["tests/test_live_chat.py"]),
                ("end-to-end custom feature suite", ["tests/test_e2e_suite.py"])]
        suites = cases = failures = errors = skipped = checks = 0
        for name, args in runs:
            print(f"\n=== {name} ===", flush=True)
            r = subprocess.run([sys.executable, *args], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
            text = r.stdout + r.stderr
            lines = text.splitlines()
            passed = sum(1 for x in lines if x.startswith("PASS"))
            for x in lines:
                if not x.startswith("PASS") and x.strip():
                    print("  " + x)
            # unittest suites print "Ran N tests" and, on trouble, "FAILED (failures=.., errors=.., skipped=..)".
            # Those are test cases; the PASS lines are individual checks, which are a different count.
            u = re.search(r"^Ran (\d+) tests? in", text, re.M)
            u_cases = int(u.group(1)) if u else 0
            u_fail = u_err = u_skip = 0
            bad = re.search(r"^FAILED \(([^)]*)\)", text, re.M)
            if bad:
                for part in bad.group(1).split(","):
                    k, _, v = part.strip().partition("=")
                    if k == "failures":
                        u_fail = int(v or 0)
                    elif k == "errors":
                        u_err = int(v or 0)
                    elif k == "skipped":
                        u_skip = int(v or 0)
            suites += 1
            checks += passed
            cases += u_cases
            failures += u_fail
            errors += u_err
            skipped += u_skip
            report = f"  {passed} checks passed"
            if u_cases:
                report += f"; {u_cases} unittest tests"
                if u_fail or u_err or u_skip:
                    report += f" ({u_fail} failed, {u_err} errors, {u_skip} skipped)"
            print(report)
            if r.returncode != 0 or u_fail or u_err or any(x.startswith("FAIL") for x in lines):
                failed.append(name)
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(data, ignore_errors=True)
    print(f"\nSuites run: {suites}   (checks passed: {checks}; unittest cases: {cases}, "
          f"failures: {failures}, errors: {errors}, skipped: {skipped})")
    print("FAILED: " + ", ".join(failed) if failed else "\nAll tests passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
