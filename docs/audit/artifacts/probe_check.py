"""Phase D: probe synthetic media with the app's own media.probe(), no AI, no network, no user data."""
import os, sys, tempfile, traceback
os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-audit-vid-")
os.environ["DATABASE_URL"] = ""
os.environ["PEAKCUT_FETCH_MODEL"] = "0"
sys.path.insert(0, ".")
from pathlib import Path
from studio import media

cases = [("valid 8s with audio", "_audit_tmp/vid/ok.mp4"),
         ("valid 5s without audio", "_audit_tmp/vid/noaudio.mp4"),
         ("random bytes, mp4 name", "_audit_tmp/vid/corrupt.mp4"),
         ("text file, mp4 name", "_audit_tmp/vid/fake.mp4"),
         ("missing file", "_audit_tmp/vid/nope.mp4"),
         ("unsupported container", "_audit_tmp/vid/clip.xyz")]
for name, p in cases:
    try:
        r = media.probe(Path(p))
        print(f"OK   {name}: { {k: r.get(k) for k in ('duration','width','height','fps','has_audio')} }")
    except Exception as e:
        print(f"RAISE {name}: {type(e).__name__}: {str(e)[:140]}")
