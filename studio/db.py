"""The database: accounts, sign-in sessions, notifications and the record of AI use.

PostgreSQL on a server (DATABASE_URL=postgresql+psycopg://...). With no DATABASE_URL it uses a SQLite file,
which is fine for one machine."""
import time

import sqlalchemy as sa

from . import config

_SQLITE = config.DATABASE_URL.startswith("sqlite")
engine = sa.create_engine(config.DATABASE_URL, pool_pre_ping=not _SQLITE, future=True, pool_size=20, max_overflow=40,
                          **({"connect_args": {"timeout": 30}} if _SQLITE else {}))

if _SQLITE:
    @sa.event.listens_for(engine, "connect")
    def _fast_sqlite(conn, _record):
        # WAL: people reading are never held up by someone writing. NORMAL: safe against crashes of the app,
        # without waiting for the disk on every single write.
        cur = conn.cursor()
        # Foreign keys are off by default in SQLite: without this, deleting a user leaves their sessions, email
        # links and notices behind. This listener is registered only when the database really is SQLite, so
        # PostgreSQL never receives a SQLite PRAGMA.
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()
meta = sa.MetaData()

users = sa.Table(
    "users", meta,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("email", sa.String(254), nullable=False, unique=True),          # always lower case
    sa.Column("name", sa.String(120), nullable=False, server_default=""),
    sa.Column("password_hash", sa.String(300)),                               # empty for Google-only accounts
    sa.Column("google_sub", sa.String(64), unique=True),
    sa.Column("is_admin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("disabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("last_seen", sa.Float),
)
sessions = sa.Table(
    "sessions", meta,
    sa.Column("token_hash", sa.String(64), primary_key=True),                 # sha256 of the cookie; the cookie itself is never stored
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("ip", sa.String(64)),
    sa.Column("agent", sa.String(300)),
)
usage = sa.Table(                                                             # one row per AI call
    "usage", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("tokens_in", sa.Integer, nullable=False, server_default="0"),   # text sent to the AI
    sa.Column("tokens_out", sa.Integer, nullable=False, server_default="0"),  # text it wrote back
    sa.Column("purpose", sa.String(60), nullable=False),
    sa.Column("creator", sa.String(80)),
    sa.Column("place", sa.String(200)),
    sa.Index("usage_user_t", "user_id", "t"),
)


email_ok = sa.Table(                                                          # addresses proven to belong to the account
    "email_ok", meta,
    sa.Column("user_id", sa.String(40), primary_key=True),                    # "_existing" marks that older accounts were counted
    sa.Column("verified_at", sa.Float, nullable=False),
)
email_tokens = sa.Table(                                                      # one-time links: verify an email, reset a password
    "email_tokens", meta,
    sa.Column("token_hash", sa.String(64), primary_key=True),                 # sha256 of the link token; the token itself is never stored
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("purpose", sa.String(10), nullable=False),                      # verify | reset
    sa.Column("expires_at", sa.Float, nullable=False),
    sa.Column("used_at", sa.Float),
)


feedback = sa.Table(                                                          # bug reports and ideas, read by admins
    "feedback", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="SET NULL")),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("kind", sa.String(10), nullable=False),                         # bug | idea | other
    sa.Column("message", sa.Text, nullable=False),
    sa.Column("page", sa.String(200), nullable=False, server_default=""),     # where in the app they were
    sa.Column("context", sa.String(1000), nullable=False, server_default=""), # e.g. the error they were looking at
    sa.Column("status", sa.String(10), nullable=False, server_default="new", index=True),  # new | seen | done
    sa.Column("updated_at", sa.Float, nullable=False),
)
notices = sa.Table(                                                           # the bell: things worth telling someone about
    "notices", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("t", sa.Float, nullable=False),
    sa.Column("kind", sa.String(20), nullable=False),                         # live | clips | post | account | feedback
    sa.Column("title", sa.String(160), nullable=False),
    sa.Column("body", sa.String(400), nullable=False, server_default=""),
    sa.Column("link", sa.String(200), nullable=False, server_default=""),
    sa.Column("ref", sa.String(80)),                                          # set when it must only be sent once
    sa.Column("read_at", sa.Float),
    sa.Index("notices_user_t", "user_id", "t"),
)


admin_log = sa.Table(                                                         # what admins did, never edited
    "admin_log", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("admin_id", sa.String(40), nullable=False),
    sa.Column("action", sa.String(30), nullable=False),                       # disable | enable | delete | role:admin | role:user
    sa.Column("target_id", sa.String(40)),
    sa.Column("detail", sa.String(300), nullable=False, server_default=""),
)


agent_tokens = sa.Table(                                                 # one row per agent that may use PeakCut
    "agent_tokens", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("label", sa.String(80), nullable=False, server_default=""),   # what it is for, in the owner's words
    sa.Column("token_hash", sa.String(64), nullable=False, unique=True),    # sha256 of the token; the token itself is never stored
    sa.Column("hint", sa.String(8), nullable=False, server_default=""),     # the last 4 characters, so tokens can be told apart
    sa.Column("scopes", sa.String(200), nullable=False, server_default="read"),   # read | jobs:write
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("last_used", sa.Float),
    sa.Column("revoked_at", sa.Float),                                      # set when the owner turns it off
)
agent_calls = sa.Table(                                                   # every call an agent made, kept as a record
    "agent_calls", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("token_id", sa.String(24), sa.ForeignKey("agent_tokens.id", ondelete="CASCADE"), nullable=False),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("tool", sa.String(60), nullable=False),
    sa.Column("args", sa.String(1000), nullable=False, server_default=""),   # what it asked for (never a secret)
    sa.Column("idem_key", sa.String(80)),                                    # the same key twice means the work is done once
    sa.Column("ok", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("error", sa.String(400), nullable=False, server_default=""),
    sa.Column("ms", sa.Integer, nullable=False, server_default="0"),
    sa.Column("result", sa.Text),                                           # the answer, so a repeat can be answered from here
    sa.Index("agent_calls_key", "token_id", "idem_key"),
)


campaign_records = sa.Table(                                                 # the last thing PeakCut checked about a campaign
    "campaign_records", meta,
    sa.Column("user_id", sa.String(40), nullable=False),
    sa.Column("key", sa.String(120), nullable=False),                        # source:id, the same campaign over time
    sa.Column("source", sa.String(40), nullable=False),                      # content-rewards | whop | whop-live | mine
    sa.Column("external_id", sa.String(120), nullable=False, server_default=""),
    sa.Column("title", sa.String(200), nullable=False, server_default=""),
    sa.Column("url", sa.String(400), nullable=False, server_default=""),
    sa.Column("verification", sa.String(20), nullable=False, server_default="unknown"),  # listed | verified | demo | entered-by-hand
    sa.Column("last_checked", sa.Float, nullable=False),                     # when these numbers were read
    sa.Column("score", sa.Float),                                           # 0-100; empty for demo data, which never scores
    sa.Column("parts", sa.Text, nullable=False, server_default="{}"),        # the four score parts, so the math can be seen
    sa.Column("record", sa.Text),                                           # the whole record as it was answered
    sa.Column("first_seen", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.PrimaryKeyConstraint("user_id", "key"),
)


drive_files = sa.Table(                                                   # files PeakCut saved to the owner's Google Drive
    "drive_files", meta,
    sa.Column("user_id", sa.String(40), nullable=False),
    sa.Column("key", sa.String(160), nullable=False),                        # clip:<job>:<clip> or daily:<date>:report|data
    sa.Column("date", sa.String(10), nullable=False),                       # YYYY-MM-DD, the folder it went in
    sa.Column("kind", sa.String(12), nullable=False),                       # clip | report | data
    sa.Column("name", sa.String(200), nullable=False),                      # its name in Drive
    sa.Column("job_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("clip_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("file_id", sa.String(120), nullable=False, server_default=""),  # Drive's own id for the file
    sa.Column("folder_id", sa.String(120), nullable=False, server_default=""),
    sa.Column("size", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("uploaded_at", sa.Float, nullable=False),
    sa.Column("mime_type", sa.String(120), nullable=False, server_default=""),
    sa.Column("checksum", sa.String(80), nullable=False, server_default=""),
    sa.Column("sync_status", sa.String(20), nullable=False, server_default="uploaded"),  # uploaded | verified | failed
    sa.Column("folder_path", sa.String(300), nullable=False, server_default=""),
    sa.Column("permission_verified", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.PrimaryKeyConstraint("user_id", "key"),
    sa.Index("drive_files_user_date", "user_id", "date"),
)


autonomy_runs = sa.Table(                                                 # bounded-autonomy workflow runs
    "autonomy_runs", meta,
    sa.Column("id", sa.String(48), primary_key=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("mode", sa.String(20), nullable=False, server_default="dry_run"),
    sa.Column("stage", sa.String(30), nullable=False, server_default="discover"),
    sa.Column("state", sa.String(20), nullable=False, server_default="running"),  # running | waiting | done | failed | stopped
    sa.Column("goal", sa.String(300), nullable=False, server_default=""),
    sa.Column("target", sa.Text, nullable=False, server_default="{}"),
    sa.Column("context", sa.Text, nullable=False, server_default="{}"),
    sa.Column("reason", sa.String(400), nullable=False, server_default=""),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.Column("ended_at", sa.Float),
)


learning_history = sa.Table(                                             # versioned, auditable learning changes
    "learning_history", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("kind", sa.String(40), nullable=False, server_default="recommendation"),
    sa.Column("old_value", sa.Text, nullable=False, server_default="{}"),
    sa.Column("new_value", sa.Text, nullable=False, server_default="{}"),
    sa.Column("evidence", sa.Text, nullable=False, server_default="[]"),
    sa.Column("sample_size", sa.Integer, nullable=False, server_default="0"),
    sa.Column("outcome_source", sa.String(120), nullable=False, server_default=""),
    sa.Column("explanation", sa.String(600), nullable=False, server_default=""),
    sa.Column("approval_status", sa.String(20), nullable=False, server_default="recommended"),  # recommended | approved | rejected | rolled_back
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Index("learning_history_user_version", "user_id", "version"),
)


media_records = sa.Table(                                                 # what PeakCut last knew about a video or a clip
    "media_records", meta,
    sa.Column("user_id", sa.String(40), nullable=False),
    sa.Column("key", sa.String(160), nullable=False),                        # video:<id> or clip:<video>:<clip>
    sa.Column("kind", sa.String(8), nullable=False),                         # video | clip
    sa.Column("job_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("clip_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("title", sa.String(200), nullable=False, server_default=""),
    sa.Column("status", sa.String(20), nullable=False, server_default=""),
    sa.Column("score", sa.Float),                                           # readiness 0-100; empty when nothing was made
    sa.Column("certainty", sa.Float),                                       # 0-1: how much of the record is proved
    sa.Column("parts", sa.Text, nullable=False, server_default="{}"),        # the four readiness parts
    sa.Column("record", sa.Text),                                           # the whole record as it was answered
    sa.Column("last_checked", sa.Float, nullable=False),
    sa.Column("first_seen", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.PrimaryKeyConstraint("user_id", "key"),
)


production_records = sa.Table(                                           # plans and quality decisions
    "production_records", meta,
    sa.Column("user_id", sa.String(40), nullable=False),
    sa.Column("key", sa.String(160), nullable=False),                        # plan:... or qc:<video>:<clip>
    sa.Column("kind", sa.String(8), nullable=False),                         # plan | qc
    sa.Column("job_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("clip_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("title", sa.String(200), nullable=False, server_default=""),
    sa.Column("decision", sa.String(20), nullable=False, server_default=""),  # can start | blocked | pass | needs a look | fail
    sa.Column("record", sa.Text),                                           # the whole answer as it was given
    sa.Column("last_checked", sa.Float, nullable=False),
    sa.Column("first_seen", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.PrimaryKeyConstraint("user_id", "key"),
)


approvals = sa.Table(                                                      # one ask, and the owner's answer
    "approvals", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("job_id", sa.String(60), nullable=False),
    sa.Column("clip_id", sa.String(60), nullable=False),
    sa.Column("accounts", sa.String(400), nullable=False, server_default=""),   # comma list; empty means any account
    sa.Column("title", sa.String(200), nullable=False, server_default=""),
    sa.Column("snapshot", sa.Text),                                          # exactly what would be posted
    sa.Column("text_hash", sa.String(64), nullable=False),                    # the snapshot's fingerprint
    sa.Column("state", sa.String(12), nullable=False, server_default="waiting"),  # waiting | approved | rejected | expired
    sa.Column("asked_by", sa.String(80), nullable=False, server_default=""),  # the agent token's label
    sa.Column("note", sa.String(400), nullable=False, server_default=""),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("decided_at", sa.Float),
    sa.Column("decided_by", sa.String(40)),
    sa.Column("artifact_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("artifact_hash", sa.String(64), nullable=False, server_default=""),
    sa.Column("artifact_version", sa.Integer, nullable=False, server_default="0"),
    sa.Column("rules_version", sa.Integer, nullable=False, server_default="0"),
    sa.Column("rules_hash", sa.String(64), nullable=False, server_default=""),
    sa.Column("expires_at", sa.Float),
)


agent_policies = sa.Table(                                                 # the owner's auto-approve policy per social account
    "agent_policies", meta,
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("account", sa.String(60), nullable=False),                    # the connected social account's id
    sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("min_score", sa.Integer, nullable=False, server_default="80"),
    sa.Column("ask_before_start", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("allow_campaigns", sa.String(600), nullable=False, server_default=""),  # comma list; empty means any
    sa.Column("daily_cap", sa.Integer, nullable=False, server_default="2"),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.PrimaryKeyConstraint("user_id", "account"),
)

agent_runs = sa.Table(                                                     # one in-app agent run, stage by stage
    "agent_runs", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("goal", sa.String(300), nullable=False, server_default=""),
    sa.Column("account", sa.String(60), nullable=False, server_default=""),  # the social account this run posts to
    sa.Column("state", sa.String(20), nullable=False, server_default="running"),  # running | waiting | done | stopped | failed
    sa.Column("stage", sa.String(20), nullable=False, server_default="check"),  # check | choose | make | selfcheck | approve | schedule | review
    sa.Column("target", sa.Text),                                           # what it picked, as JSON
    sa.Column("job_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("reason", sa.String(400), nullable=False, server_default=""),
    sa.Column("stop_requested", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.Column("ended_at", sa.Float),
)

agent_steps = sa.Table(                                                    # saved checkpoints: one row per stage attempt
    "agent_steps", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("run_id", sa.String(24), sa.ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("user_id", sa.String(40), nullable=False),
    sa.Column("video", sa.Integer, nullable=False, server_default="1"),          # video number in a batch run
    sa.Column("stage", sa.String(20), nullable=False),
    sa.Column("attempt", sa.Integer, nullable=False, server_default="1"),
    sa.Column("state", sa.String(20), nullable=False, server_default="in_progress"),  # in_progress | completed | awaiting_human | failed
    sa.Column("tools", sa.String(200), nullable=False, server_default=""),
    sa.Column("approval_id", sa.String(24), nullable=False, server_default=""),
    sa.Column("note", sa.String(400), nullable=False, server_default=""),
    sa.Column("result", sa.Text),
    sa.Column("started_at", sa.Float, nullable=False),
    sa.Column("ended_at", sa.Float),
    sa.Index("agent_steps_run", "run_id", "stage", "attempt"),
)


supervisor_decisions = sa.Table(                                           # Hermes planner decisions, audit only
    "supervisor_decisions", meta,
    sa.Column("id", sa.String(32), primary_key=True),
    sa.Column("user_id", sa.String(40), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("run_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("decision", sa.String(20), nullable=False),                    # proceed | skip | needs_owner | pause | stop
    sa.Column("campaign_id", sa.String(120), nullable=False, server_default=""),
    sa.Column("rule_version", sa.String(40), nullable=False, server_default=""),
    sa.Column("account_ids", sa.Text, nullable=False, server_default="[]"),
    sa.Column("planned_actions", sa.Text, nullable=False, server_default="[]"),
    sa.Column("evidence_refs", sa.Text, nullable=False, server_default="[]"),
    sa.Column("reason", sa.String(600), nullable=False, server_default=""),
    sa.Column("blockers", sa.Text, nullable=False, server_default="[]"),
    sa.Column("actor", sa.String(120), nullable=False, server_default=""),
    sa.Column("created_at", sa.Float, nullable=False, index=True),
)


workflow_runs = sa.Table(                                                 # one campaign or processing run, restart-safe
    "workflow_runs", meta,
    sa.Column("id", sa.String(48), primary_key=True),                       # run_id
    sa.Column("user_id", sa.String(40), nullable=False, server_default="", index=True),
    sa.Column("job_id", sa.String(60), nullable=False, server_default="", index=True),
    sa.Column("source_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("state", sa.String(32), nullable=False, server_default="CREATED"),
    sa.Column("state_version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("error_code", sa.String(40), nullable=False, server_default=""),
    sa.Column("error_message", sa.String(400), nullable=False, server_default=""),
    sa.Column("config_snapshot", sa.Text, nullable=False, server_default="{}"),  # non-secret settings only
    sa.Column("provenance", sa.Text, nullable=False, server_default="{}"),       # source/tool/model details
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
    sa.Column("completed_at", sa.Float),
)

workflow_artifacts = sa.Table(                                            # every source and generated media artifact
    "workflow_artifacts", meta,
    sa.Column("id", sa.String(48), primary_key=True),                       # artifact_id
    sa.Column("run_id", sa.String(48), nullable=False, server_default="", index=True),
    sa.Column("user_id", sa.String(40), nullable=False, server_default="", index=True),
    sa.Column("job_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("clip_id", sa.String(60), nullable=False, server_default=""),
    sa.Column("kind", sa.String(12), nullable=False, server_default="clip"),  # source | clip
    sa.Column("local_path", sa.String(600), nullable=False, server_default=""),
    sa.Column("storage_key", sa.String(300), nullable=False, server_default=""),
    sa.Column("source_url", sa.String(600), nullable=False, server_default=""),
    sa.Column("canonical_source_id", sa.String(80), nullable=False, server_default=""),
    sa.Column("source_hash", sa.String(64), nullable=False, server_default=""),
    sa.Column("output_hash", sa.String(64), nullable=False, server_default=""),
    sa.Column("file_size", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("start_offset", sa.Float),
    sa.Column("end_offset", sa.Float),
    sa.Column("duration", sa.Float),
    sa.Column("width", sa.Integer),
    sa.Column("height", sa.Integer),
    sa.Column("fps", sa.Float),
    sa.Column("video_codec", sa.String(60), nullable=False, server_default=""),
    sa.Column("audio_codec", sa.String(60), nullable=False, server_default=""),
    sa.Column("audio_streams", sa.Integer),
    sa.Column("container", sa.String(120), nullable=False, server_default=""),
    sa.Column("transcript_model", sa.String(160), nullable=False, server_default=""),
    sa.Column("transcript_version", sa.String(120), nullable=False, server_default=""),
    sa.Column("scene_detector_version", sa.String(80), nullable=False, server_default=""),
    sa.Column("fingerprint_visual", sa.String(160), nullable=False, server_default=""),
    sa.Column("fingerprint_audio", sa.String(160), nullable=False, server_default=""),
    sa.Column("qc_result", sa.Text, nullable=False, server_default="{}"),
    sa.Column("qc_passed", sa.Boolean),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
)

workflow_events = sa.Table(                                               # structured workflow history (safe fields only)
    "workflow_events", meta,
    sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    sa.Column("t", sa.Float, nullable=False, index=True),
    sa.Column("event", sa.String(60), nullable=False),
    sa.Column("user_id", sa.String(40), nullable=False, server_default=""),
    sa.Column("run_id", sa.String(48), nullable=False, server_default="", index=True),
    sa.Column("artifact_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("attempt_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("from_state", sa.String(32), nullable=False, server_default=""),
    sa.Column("to_state", sa.String(32), nullable=False, server_default=""),
    sa.Column("state_version", sa.Integer, nullable=False, server_default="0"),
    sa.Column("error_code", sa.String(40), nullable=False, server_default=""),
    sa.Column("detail", sa.String(400), nullable=False, server_default=""),
    sa.Column("data", sa.Text, nullable=False, server_default="{}"),
)

publish_attempts = sa.Table(                                              # every retryable external publish attempt
    "publish_attempts", meta,
    sa.Column("id", sa.String(48), primary_key=True),                       # attempt_id
    sa.Column("user_id", sa.String(40), nullable=False, server_default="", index=True),
    sa.Column("run_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("artifact_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("post_id", sa.String(40), nullable=False, server_default="", index=True),
    sa.Column("platform", sa.String(20), nullable=False, server_default=""),
    sa.Column("account", sa.String(60), nullable=False, server_default=""),
    sa.Column("approval_id", sa.String(24), nullable=False, server_default=""),
    sa.Column("idempotency_key", sa.String(160), nullable=False, server_default=""),
    sa.Column("state", sa.String(16), nullable=False, server_default="started"),  # started | succeeded | failed | unknown
    sa.Column("remote_id", sa.String(160), nullable=False, server_default=""),
    sa.Column("response_status", sa.Integer),
    sa.Column("error_code", sa.String(40), nullable=False, server_default=""),
    sa.Column("error_message", sa.String(400), nullable=False, server_default=""),
    sa.Column("response", sa.Text, nullable=False, server_default="{}"),
    sa.Column("started_at", sa.Float, nullable=False),
    sa.Column("finished_at", sa.Float),
)

idempotency_keys = sa.Table(                                              # same key = same work, never twice
    "idempotency_keys", meta,
    sa.Column("scope", sa.String(24), primary_key=True),                    # download | render | storage_upload | publish
    sa.Column("key", sa.String(160), primary_key=True),
    sa.Column("user_id", sa.String(40), nullable=False, server_default=""),
    sa.Column("state", sa.String(16), nullable=False, server_default="in_progress"),  # in_progress | succeeded | failed | unknown
    sa.Column("attempt_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("run_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("artifact_id", sa.String(48), nullable=False, server_default=""),
    sa.Column("result_ref", sa.String(160), nullable=False, server_default=""),
    sa.Column("result", sa.Text, nullable=False, server_default="{}"),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
)


publish_plans = sa.Table(                                                 # one clip, many target accounts
    "publish_plans", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("job_id", sa.String(60), nullable=False),
    sa.Column("clip_id", sa.String(60), nullable=False),
    sa.Column("title", sa.String(200), nullable=False, server_default=""),
    sa.Column("targets", sa.Text, nullable=False, server_default="[]"),        # eligible targets as JSON
    sa.Column("skipped", sa.Text, nullable=False, server_default="[]"),        # skipped targets with reasons
    sa.Column("requires_approval", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("state", sa.String(24), nullable=False, server_default="draft"),
    sa.Column("approval_id", sa.String(24), nullable=False, server_default=""),
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
)

publish_jobs = sa.Table(                                                  # one independent job per target account
    "publish_jobs", meta,
    sa.Column("id", sa.String(24), primary_key=True),
    sa.Column("plan_id", sa.String(24), sa.ForeignKey("publish_plans.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("user_id", sa.String(40), nullable=False, index=True),
    sa.Column("post_id", sa.String(40), nullable=False, server_default=""),     # the queue post this job follows
    sa.Column("account_id", sa.String(60), nullable=False),
    sa.Column("platform", sa.String(20), nullable=False, server_default=""),
    sa.Column("scheduled_at", sa.Float),
    sa.Column("visibility", sa.String(20), nullable=False, server_default=""),
    sa.Column("state", sa.String(20), nullable=False, server_default="pending"),
    sa.Column("last_error_code", sa.String(40), nullable=False, server_default=""),
    sa.Column("idempotency_key", sa.String(160), nullable=False, server_default=""),  # content+destination+slot
    sa.Column("created_at", sa.Float, nullable=False),
    sa.Column("updated_at", sa.Float, nullable=False),
)


def init():
    meta.create_all(engine)
    # Additive, recorded migrations (including the old agent_steps.video upgrade). A failure stops startup:
    # a half-migrated database must not serve publishing or rendering.
    from . import migrations
    migrations.run(engine)


def now() -> float:
    return time.time()
