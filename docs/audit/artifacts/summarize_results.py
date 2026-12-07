import re, pathlib
log = pathlib.Path("docs/audit/artifacts/baseline_tests.log").read_text(encoding="utf-8", errors="replace").splitlines()
rows, cur = [], None
for line in log:
    m = re.match(r"^=== (.+) ===$", line.strip())
    if m:
        cur = {"suite": m.group(1), "checks": 0, "failed": False, "notes": []}
        rows.append(cur)
        continue
    if cur is None:
        continue
    if line.startswith("FAIL"):
        cur["failed"] = True
        cur["notes"].append(line.strip()[:160])
    s = re.match(r"^\s+(\d+) checks passed$", line)
    if s:
        cur["checks"] = int(s.group(1))
    if "Ran " in line and " tests" in line:
        cur["notes"].append(line.strip())
    if line.strip() == "OK":
        cur["notes"].append("unittest OK")
    if line.strip().startswith(("ModuleNotFoundError", "zoneinfo.", "ZoneInfoNotFoundError", "Traceback", "AssertionError")):
        cur["notes"].append(line.strip()[:160])

total = sum(r["checks"] for r in rows)
failed = [r for r in rows if r["failed"]]
print(f"suites={len(rows)} checks={total} failed_suites={len(failed)}")
for r in rows:
    flag = "FAIL" if r["failed"] else "pass"
    print(f"{flag}\t{r['checks']:>3}\t{r['suite']}")
print("\n--- details ---")
for r in failed:
    print(f"\n## {r['suite']}")
    for n in dict.fromkeys(r["notes"]):
        print("  " + n)
