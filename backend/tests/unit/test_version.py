from cashflow import __version__, main


def test_version() -> None:
    assert __version__ == "0.1.0"


def test_main_shows_version() -> None:
    assert __version__ in main()
