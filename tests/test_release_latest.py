import pytest

from tasks.release_latest import main, should_promote


@pytest.mark.parametrize(
    ("version", "current"),
    [
        ("2026.1.0", ""),
        ("2026.1.0", "1.1.1"),
        ("2026.1.0", "2026.01.0"),
        ("2026.1.0", "unknown"),
        ("2026.1.0", "2026.1.0"),
        ("2026.1.10", "2026.1.9"),
        ("2026.10.0", "2026.9.9"),
        ("2027.1.0", "2026.12.99"),
    ],
)
def test_promotes_an_equal_or_newer_version_or_replaces_a_legacy_label(version, current):
    assert should_promote(version, current)


@pytest.mark.parametrize(
    ("version", "current"),
    [
        ("2026.1.9", "2026.1.10"),
        ("2026.9.9", "2026.10.0"),
        ("2026.12.99", "2027.1.0"),
        ("2026.9.9", "v2026.10.0"),
        ("2026.9.9", "2026.10.0-rc.1"),
    ],
)
def test_keeps_a_newer_current_version(version, current):
    assert not should_promote(version, current)


@pytest.mark.parametrize("version", ["2026.13.0", "2026.1.0-rc.1"])
def test_cli_rejects_an_invalid_or_prerelease_candidate(version, capsys):
    with pytest.raises(SystemExit) as error:
        main(["--", version, ""])
    assert error.value.code == 2
    assert "Expected a stable CalVer version" in capsys.readouterr().err


@pytest.mark.parametrize(("current", "decision"), [("", "promote"), ("2026.1.10", "keep")])
def test_cli_prints_the_promotion_decision(current, decision, capsys):
    main(["--", "2026.1.9", current])
    assert capsys.readouterr().out == f"{decision}\n"
