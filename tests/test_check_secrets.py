"""The pre-commit guard that keeps local secret values out of commits. Values are made up."""

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_secrets.py"
SETTINGS = "SMARTAPI_API_KEY=abcDEF123xyz\nSMARTAPI_PIN=1234\n# NOTE=commented-out-value\nEMPTY=\n"


def run(tmp: Path, *files: Path) -> subprocess.CompletedProcess[str]:
    settings = tmp / "settings.txt"
    settings.write_text(SETTINGS, encoding="utf-8")
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(SCRIPT), "--env", str(settings), *map(str, files)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_blocks_a_file_holding_a_secret_value_without_printing_it(tmp_path: Path) -> None:
    leaked = tmp_path / "leak.py"
    leaked.write_text('KEY = "abcDEF123xyz"\n', encoding="utf-8")
    result = run(tmp_path, leaked)
    assert result.returncode == 1
    assert "SMARTAPI_API_KEY" in result.stderr
    assert "abcDEF123xyz" not in result.stderr + result.stdout


def test_short_pins_and_comments_do_not_cause_false_alarms(tmp_path: Path) -> None:
    clean = tmp_path / "clean.py"
    clean.write_text("year = 1234\nnote = 'commented-out-value'\n", encoding="utf-8")
    assert run(tmp_path, clean).returncode == 0


def test_passes_without_a_settings_file(tmp_path: Path) -> None:
    file = tmp_path / "any.py"
    file.write_text("x = 1\n", encoding="utf-8")
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(SCRIPT), "--env", str(tmp_path / "absent"), str(file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
