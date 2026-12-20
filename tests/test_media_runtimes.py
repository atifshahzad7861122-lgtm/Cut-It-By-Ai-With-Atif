"""yt-dlp gets Node or Bun when this computer has them, and falls back to its default (Deno) when it does not,
so a machine without Node or Bun still downloads YouTube videos. Nothing leaves this machine."""
import os, sys, tempfile
os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-runtimes-"); os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")
from studio import media
fails = []


def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + (f"  {x}" if x and not ok else "")); ok or fails.append(n)


real_which = media.shutil.which
try:
    media.shutil.which = lambda name, *a, **k: None
    check("no Node or Bun: only yt-dlp's default Deno is offered", media._js_runtimes() == {"deno": {}},
          str(media._js_runtimes()))

    media.shutil.which = lambda name, *a, **k: "C:/node/node.exe" if name == "node" else None
    check("Node on the PATH: Deno and Node are offered", media._js_runtimes() == {"deno": {}, "node": {}},
          str(media._js_runtimes()))

    media.shutil.which = lambda name, *a, **k: f"C:/bin/{name}.exe"
    check("Node and Bun on the PATH: all three are offered",
          media._js_runtimes() == {"deno": {}, "node": {}, "bun": {}}, str(media._js_runtimes()))

    media.shutil.which = lambda name, *a, **k: "C:/bun/bun.exe" if name == "bun" else None
    check("only Bun on the PATH: Deno and Bun are offered", media._js_runtimes() == {"deno": {}, "bun": {}},
          str(media._js_runtimes()))
finally:
    media.shutil.which = real_which

check("real PATH: whatever is installed is reported, Deno always present",
      isinstance(media._js_runtimes(), dict) and "deno" in media._js_runtimes()
      and set(media._js_runtimes()) <= {"deno", "node", "bun"}, str(media._js_runtimes()))

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
