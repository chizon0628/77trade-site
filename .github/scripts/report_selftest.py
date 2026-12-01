"""Turn a selftest JSON into GitHub annotations (readable via the check-runs API)
and fail the step if any check failed or the file is missing."""
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

path, label = sys.argv[1], sys.argv[2]
p = Path(path)
if not p.exists():
    print(f"::error title=selftest {label}::no result file — the program did not finish the self-test")
    sys.exit(1)
r = json.loads(p.read_text("utf-8"))
for name, c in r["checks"].items():
    if c["ok"]:
        info = json.dumps(c.get("info"), ensure_ascii=False)[:600]
        print(f"::notice title={label} OK {name}::{info}")
    else:
        print(f"::error title={label} FAIL {name}::{c.get('error', '')[:600]}")
sys.exit(0 if r.get("passed") else 1)
