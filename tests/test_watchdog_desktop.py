"""Desktop Code seats stay seated when their key pid is gone but the CLI is not."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECK = ROOT / "tests" / "watchdog_desktop_reap.sh"


def test_desktop_seat_survives_and_stale_seat_is_reaped():
    result = subprocess.run(
        ["bash", str(CHECK)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "desktop-kept" in result.stdout
    assert "stale-reaped" in result.stdout
