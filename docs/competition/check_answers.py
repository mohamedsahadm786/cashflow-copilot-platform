"""Word counts of 10_PORTAL_ANSWERS.md against the portal's limits: exit 1 if any is over."""
import re
import sys
from pathlib import Path

text = (Path(__file__).parent / "10_PORTAL_ANSWERS.md").read_text(encoding="utf-8")
bad = 0
for m in re.finditer(r"^## (.+?) \[(\d+|-)\]\n(.*?)(?=^## |\Z)", text, re.S | re.M):
    n = len(m[3].split())
    over = m[2] != "-" and n > int(m[2])
    bad += over
    print(f"{'OVER' if over else 'ok':4} {n:4} / {m[2]:>4}  {m[1]}")
sys.exit(bool(bad))
