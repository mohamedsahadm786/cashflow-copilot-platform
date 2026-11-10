"""The whole corpus can move to a new "today" and still pass every validator check.

Runs the real tools on a copy in a temporary folder; the repo's corpus is never touched.
"""

import json
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def test_redate_one_week_then_validate(tmp_path: Path) -> None:
    shutil.copytree(REPO / "corpus", tmp_path / "corpus")
    env_example = (REPO / ".env.example").read_text(encoding="utf-8")
    today = date.fromisoformat(
        json.loads((REPO / "corpus/CORPUS.json").read_text(encoding="utf-8"))["as_of_date"]
    )
    target = today + timedelta(days=7)
    (tmp_path / ".env.example").write_text(
        env_example.replace(f"AS_OF_DATE={today}", f"AS_OF_DATE={target}"), encoding="utf-8"
    )
    tools = tmp_path / "corpus/tools"

    redate = subprocess.run(  # noqa: S603  (our own script, fixed arguments)
        [sys.executable, str(tools / "redate.py"), "--to", target.isoformat()],
        capture_output=True,
        text=True,
        check=False,
    )
    assert redate.returncode == 0, redate.stderr

    validate = subprocess.run(  # noqa: S603
        [sys.executable, str(tools / "validate.py")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert validate.returncode == 0, validate.stdout[-2000:]
    assert " 0 errors" in validate.stdout
