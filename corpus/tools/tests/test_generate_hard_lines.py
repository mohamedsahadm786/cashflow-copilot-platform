import json
from collections import Counter

from generate_hard_lines import OUT, generate


def test_the_committed_set_is_what_the_generator_makes() -> None:
    """Deterministic (seed 2026): regenerate after any change to the generator or the corpus."""
    data = generate()
    assert json.loads(OUT.read_text(encoding="utf-8")) == json.loads(json.dumps(data))


def test_every_line_is_labelled_synthetic_with_the_planned_mix() -> None:
    data = generate()
    lines = data["lines"]
    assert data["synthetic"] and all(ln["synthetic"] for ln in lines)
    assert len(lines) == 300 == sum(data["counts"].values())
    assert len({ln["id"] for ln in lines}) == 300
    assert Counter(bool(ln["expect"]) for ln in lines) == {True: 175, False: 125}
    for ln in lines:  # the truth never pays more than the line brought in
        paid = sum(float(v) for v in ln["expect"].values())
        assert paid <= float(ln["amount"]) + 1e-9, ln["id"]
