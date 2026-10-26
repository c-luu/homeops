"""Terminal progress is separate from the read-only verification service."""

from time import monotonic

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn


class VerificationProgress:
    def __init__(self, console: Console | None = None):
        self.console = console or Console(stderr=True)
        self.live = Progress(
            SpinnerColumn(),
            TextColumn("{task.description}", markup=False),
            TimeElapsedColumn(),
            console=self.console,
            transient=False,
        )
        self.task = None
        self.started = monotonic()

    def __enter__(self):
        if self.console.is_terminal:
            self.live.start()
            self.task = self.live.add_task("Starting verification", total=None)
        return self

    def __call__(self, event: dict) -> None:
        text = f"{event['stage']}: {event.get('message', '')}"
        if "completed" in event:
            text += f"; {event['completed']}"
            if event.get("total") is not None:
                text += f"/{event['total']}"
        if self.task is not None:
            if event.get("error"):
                self.console.print(text, markup=False)
            self.live.update(self.task, description=text)
        else:
            self.console.print(f"[{monotonic() - self.started:.0f}s] {text}", markup=False)

    def __exit__(self, exc_type, exc, traceback):
        if self.task is not None:
            if exc_type is not None:
                self.live.update(
                    self.task, description="Verification interrupted or failed; no new approval"
                )
            self.live.stop()
