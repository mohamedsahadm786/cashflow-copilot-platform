def test_ci_catches_a_broken_test() -> None:
    # Deliberately wrong: proves CI fails the PR. Removed in the next commit.
    assert 1 + 1 == 3
