"""Print a safe deployment checklist for this PeakCut install and exit non-zero if a required check fails.

    python tools/verify_deployment.py
    python tools/verify_deployment.py --json

It only reads local settings and saved data. It never uploads, posts or calls a social platform.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    as_json = "--json" in sys.argv[1:]
    from studio import db, deployment
    try:
        db.init()
    except Exception as e:  # noqa: BLE001 - the report shows the database row as a failure
        print("Database start failed: " + str(e)[:200], file=sys.stderr)
    rep = deployment.verify()
    if as_json:
        print(json.dumps(rep, indent=2, default=str))
    else:
        print("PeakCut deployment check")
        for c in rep["checks"]:
            mark = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}.get(c["status"], "INFO")
            print(f"  [{mark}] {c['name']}: {c['detail']}")
        s = rep["summary"]
        print(f"\n{rep['ok'] and 'Ready' or 'Needs attention'}: {s['passed']} passed, {s['failed']} failed, "
              f"{s['warnings']} warnings, {s['skipped']} skipped.")
        print(rep.get("limits") or "")
    return 0 if rep.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
