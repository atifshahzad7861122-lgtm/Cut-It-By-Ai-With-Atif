"""Create, list or turn off an agent token from the command line.

    python tools/agent_token.py new "Hermes" read jobs:write runs:write supervisor:write
    python tools/agent_token.py list
    python tools/agent_token.py off <token id>

An agent uses the token at /api/agent/v1/ instead of signing in: it can do only what the token allows, every
call is written down, and it never sees the owner's saved sign-ins, settings or bank of accounts. `runs:write`
lets it start, pause, resume and stop in-app agent runs; it still cannot approve a start, approve a clip or
change a policy. Keep the token out of files that go into git.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio import auth, config, db, agenttools, ctx  # noqa: E402


def whose() -> str:
    """Which account the agent works for. With no sign-in there is one owner; on a site with accounts the
    account has to be named in PEAKCUT_AGENT_USER."""
    named = (config.env("PEAKCUT_AGENT_USER") or "").strip()
    if named:
        return named
    if config.ACCOUNTS:
        raise SystemExit("Set PEAKCUT_AGENT_USER to the account id the agent should work for.")
    return auth.local_user().id


def main(argv) -> int:
    db.init()
    uid = whose()
    with ctx.as_user(uid):
        if not argv or argv[0] in ("-h", "--help", "help"):
            print(__doc__)
            return 0
        if argv[0] == "new":
            label = argv[1] if len(argv) > 1 else "Agent"
            scopes = argv[2:] or ["read"]
            made = agenttools.create_token(label, scopes)
            print(f"Token for '{made['label']}' ({', '.join(made['scopes'])}), id {made['id']}:")
            print()
            print(f"  {made['token']}")
            print()
            print("Save it now: PeakCut keeps only a fingerprint of it and cannot show it again.")
            return 0
        if argv[0] == "list":
            rows = agenttools.list_tokens()
            if not rows:
                print("No agent tokens yet.")
            for t in rows:
                state = "turned off" if t["revoked"] else "working"
                print(f"{t['id']}  {t['label']:<24} {','.join(t['scopes']):<18} ...{t['hint']}  {state}")
            return 0
        if argv[0] == "off" and len(argv) > 1:
            agenttools.revoke(argv[1])
            print("Turned off.")
            return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
