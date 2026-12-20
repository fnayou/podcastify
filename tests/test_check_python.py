import subprocess
import sys

import pytest

from tools import check_python


class TestMinimum:
    def test_reads_requires_python_from_the_project(self):
        assert check_python.minimum(check_python.PYPROJECT.read_text(encoding="utf-8")) == (3, 14)

    def test_parses_spaces_around_the_operator(self):
        assert check_python.minimum('[project]\nrequires-python = ">= 3.20"\n') == (3, 20)

    def test_missing_declaration_is_an_error(self):
        with pytest.raises(ValueError, match="requires-python"):
            check_python.minimum("[project]\nname = 'x'\n")


class TestMain:
    def test_current_interpreter_passes(self, capsys):
        assert check_python.main([sys.executable]) == 0
        assert "needs 3.14 or newer" in capsys.readouterr().out

    def test_defaults_to_the_running_interpreter(self, capsys):
        assert check_python.main([]) == 0
        assert sys.executable in capsys.readouterr().out

    def test_old_interpreter_fails_with_the_versions(self, mocker, capsys):
        mocker.patch.object(check_python, "version_of", return_value=(3, 12))
        assert check_python.main([".venv/bin/python"]) == 1
        assert ".venv/bin/python is Python 3.12; podcastify needs 3.14 or newer" in capsys.readouterr().out

    def test_missing_interpreter_fails(self, capsys):
        assert check_python.main(["/nonexistent/python"]) == 1
        assert "Could not run /nonexistent/python" in capsys.readouterr().out

    def test_runs_as_a_script(self):
        result = subprocess.run(
            [sys.executable, str(check_python.PYPROJECT.parent / "tools" / "check_python.py"), sys.executable],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
