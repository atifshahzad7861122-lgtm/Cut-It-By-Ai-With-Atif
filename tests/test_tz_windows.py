"""Pacific time on Windows: the real timezone database is used (tzdata is a declared dependency now), daylight
saving is handled, and when no database is available PeakCut waits safely instead of guessing the wrong reset hour."""
import os
import sys
import tempfile
import time
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-tz-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import posting  # noqa: E402

fails = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"   {extra}" if extra and not ok else ""))
    if not ok:
        fails.append(name)


check("tzdata is installed, so ZoneInfo can read Pacific time", bool(ZoneInfo("America/Los_Angeles")))
check("tzdata is a declared dependency", any(line.strip().startswith("tzdata") for line in
                                             open("requirements.txt", encoding="utf-8").read().splitlines()))

# ---- daylight saving: the same zone is -8 in winter and -7 in summer
winter = datetime(2026, 1, 15, 12, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
summer = datetime(2026, 7, 15, 12, 0, tzinfo=ZoneInfo("America/Los_Angeles"))
check("January is Pacific Standard Time (UTC-8)", winter.utcoffset().total_seconds() == -8 * 3600)
check("July is Pacific Daylight Time (UTC-7)", summer.utcoffset().total_seconds() == -7 * 3600)

# ---- the reset time is the next real midnight in California, not a fixed offset
mid = posting._pacific_midnight()
check("the YouTube reset is a real time in the future", mid is not None and time.time() < mid < time.time() + 25 * 3600)
if mid:
    local = datetime.fromtimestamp(mid, ZoneInfo("America/Los_Angeles"))
    check("...at midnight in California, to the second", (local.hour, local.minute, local.second) == (0, 0, 0), str(local))
    check("...and it is the *next* midnight", 0 < (mid - time.time()) <= 24 * 3600 + 3600)

# ---- no timezone database at all: wait safely, never pretend it is midnight
class Missing(Exception):
    pass


def no_zone():
    raise Missing("no timezone data")


real = posting._pacific_zone
posting._pacific_zone = no_zone
try:
    check("without timezone data the reset time is unknown (not guessed)", posting._pacific_midnight() is None)
finally:
    posting._pacific_zone = real

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)