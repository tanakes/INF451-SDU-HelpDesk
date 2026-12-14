"""Count collected tests per file, for the documentation tables."""
from __future__ import annotations

import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

root = Path(__file__).resolve().parent.parent
result = subprocess.run(
    [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests/"],
    capture_output=True, text=True, cwd=root,
)
if result.returncode not in (0, 5):
    print("rc", result.returncode)
    print(result.stdout[-2000:])
    print(result.stderr[-2000:])
counts: Counter[str] = Counter()
for line in result.stdout.splitlines():
    if "::" not in line:
        continue
    file = line.split("::")[0].split("/")[-1].split("\\")[-1]
    counts[file] += 1
for name, count in sorted(counts.items()):
    print(f"| {name} | {count} |")
print("total", sum(counts.values()))
