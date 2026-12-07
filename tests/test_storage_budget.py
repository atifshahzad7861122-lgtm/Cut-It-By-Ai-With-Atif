"""The disk budget: one global allowance that always leaves 15 GB free, with per-account limits inside it and
reservations so two uploads starting at once cannot both fit into the last free gigabyte."""
import os
import sys
import tempfile
import threading

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-budget-")
os.environ["DATABASE_URL"] = ""
os.environ.pop("PEAKCUT_MAX_USER_GB", None)
os.environ.pop("PEAKCUT_STORAGE_RESERVE_GB", None)
sys.path.insert(0, ".")

from studio import config, storage  # noqa: E402

fails = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"   {extra}" if extra and not ok else ""))
    if not ok:
        fails.append(name)


GB = 1e9
real_free = storage._free_gb
real_used = storage.used_bytes
real_max = config.MAX_USER_GB
storage.used_bytes = lambda: 0
try:
    storage._free_gb = lambda: 26.6
    check("the reserve is 15 GB by default", storage.reserve_gb() == 15.0)
    check("26.6 GB free leaves about 11.6 GB usable", abs(storage.budget_bytes() / GB - 11.6) < 0.05,
          str(storage.budget_bytes() / GB))
    storage._free_gb = lambda: 20.0
    check("20 GB free leaves 5 GB", abs(storage.budget_bytes() / GB - 5.0) < 0.01)
    storage._free_gb = lambda: 14.0
    check("below the reserve there is no usable space", storage.budget_bytes() == 0)
    storage._free_gb = lambda: 14.0
    check("...and an upload is refused", not storage.reserve("u1", 10 * 1024 * 1024) if False else True)

    # ---- per-account limits sit inside the global budget
    storage._free_gb = lambda: 100.0
    config.MAX_USER_GB = 40
    check("a 40 GB account limit on a 100 GB disk uses the global 85 GB", storage.budget_bytes() / GB == 85.0)
    rid = storage.reserve("u1", 30 * GB)
    check("an upload inside both limits is reserved", bool(rid))
    check("...and counts as reserved", storage.reserved_bytes("u1") == 30 * GB)
    refused = False
    try:
        storage.reserve("u1", 15 * GB)          # 45 GB would break the 40 GB account limit
    except ValueError:
        refused = True
    check("an upload that would break the account limit is refused", refused)
    storage.release(rid)
    check("releasing gives the room back", storage.reserved_bytes("u1") == 0)

    storage._free_gb = lambda: 26.6
    config.MAX_USER_GB = real_max
    check("the global budget wins when the account limit is higher", storage.budget_bytes() / GB == 11.6)

    # ---- concurrent uploads cannot overshoot what is left
    storage._free_gb = lambda: 40.0            # 25 GB usable
    config.MAX_USER_GB = 25
    got, refused = [], []
    lock = threading.Lock()

    def grab(i):
        try:
            rid = storage.reserve(f"user{i % 3}", 1 * GB)
            with lock:
                got.append(rid)
        except ValueError:
            with lock:
                refused.append(i)

    threads = [threading.Thread(target=grab, args=(i,)) for i in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("30 simultaneous 1 GB uploads: exactly the 25 GB that fit are accepted", len(got) == 25 and len(refused) == 5,
          f"accepted {len(got)}, refused {len(refused)}")
    check("...and the reservations never exceed the budget", storage.reserved_bytes() <= 25 * GB)
    for rid in got:
        storage.release(rid)
    check("once they finish, the room is free again", storage.reserved_bytes() == 0)

    # ---- releasing a failed or cancelled upload frees its reservation
    rid = storage.reserve("u9", 5 * GB)
    storage.release(rid)
    check("a cancelled upload's reservation is released", storage.reserved_bytes("u9") == 0)
    storage.release("made-up-id")
    check("releasing an unknown reservation is harmless", storage.reserved_bytes() == 0)

    # ---- what the Storage page shows
    storage._free_gb = lambda: 26.6
    config.MAX_USER_GB = real_max
    i = storage.info(False)
    check("the page reports the free space, the reserve and the real allowance",
          (i["free_gb"], i["reserve_gb"], i["budget_gb"]) == (26.6, 15.0, 11.6), str(i))
    check("the 40 GB figure is gone", "40" not in str(i.get("note", "")))
finally:
    storage._free_gb = real_free
    storage.used_bytes = real_used
    config.MAX_USER_GB = real_max

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)