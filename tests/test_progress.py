from io import StringIO

import pytest
from rich.console import Console

from homeops.progress import VerificationProgress


@pytest.mark.parametrize("terminal", [False, True])
def test_progress_counts_errors_and_completion_remain_readable(terminal):
    output = StringIO()
    console = Console(
        file=output,
        force_terminal=terminal,
        force_interactive=terminal,
        color_system=None,
        width=160,
    )
    with VerificationProgress(console) as progress:
        progress({"stage": "Android inventory", "message": "root 1/4"})
        progress(
            {
                "stage": "Android metadata",
                "message": "collecting sizes",
                "completed": 512,
                "total": 5000,
            }
        )
        if terminal:
            progress.live.refresh()
        progress(
            {
                "stage": "Android inventory",
                "message": "metadata timed out after 7s",
                "error": "timeout",
            }
        )
        progress(
            {
                "stage": "Verification complete",
                "message": "cleanup blocked",
                "completed": 0,
                "total": 118,
            }
        )
    text = output.getvalue()
    assert "512/5000" in text
    assert "timed out after 7s" in text
    assert "Verification complete" in text
    assert "0/118" in text


def test_interrupted_terminal_progress_stops_and_does_not_claim_completion():
    output = StringIO()
    progress = VerificationProgress(Console(file=output, force_terminal=True, color_system=None))
    with pytest.raises(KeyboardInterrupt), progress:
        progress({"stage": "Android metadata", "message": "collecting sizes"})
        raise KeyboardInterrupt
    assert "interrupted or failed" in output.getvalue()
    assert "Verification complete" not in output.getvalue()
    assert not progress.live.live.is_started
