import json
import subprocess
from pathlib import Path

import pytest

from homeops import reading
from homeops.reading import (
    ReadingError,
    convert_markdown,
    output_path,
    reading_config,
    run_tool,
    validate_epub,
)

FIXTURE = Path(__file__).parent / "fixtures" / "reading" / "multipage"


def test_output_path_is_stable_and_collision_safe(tmp_path: Path) -> None:
    config = reading_config(output_dir=tmp_path)
    first = output_path("A useful book", "source.md", config)
    first.touch()
    second = output_path("A useful book", "source.md", config)
    assert second != first
    assert second.name.endswith("-2.epub")
    assert output_path("A useful book", "source.md", config).name == second.name


def test_run_tool_uses_argument_list_and_no_shell() -> None:
    calls = []

    def fake_runner(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "ok", "")

    result = run_tool("pandoc", ["input.md", "--output", "book.epub"], timeout=2, runner=fake_runner)
    assert result.returncode == 0
    assert calls[0][0] == ["pandoc", "input.md", "--output", "book.epub"]
    assert calls[0][1]["shell"] is False


def test_markdown_conversion_preserves_source_and_records_metadata(tmp_path: Path) -> None:
    source = tmp_path / "guide.md"
    source.write_text("# Guide\n\n```python\nprint('ok')\n```\n", encoding="utf-8")
    calls = []

    def fake_runner(command, **kwargs):
        calls.append(command)
        output = Path(command[command.index("--output") + 1])
        output.write_bytes(b"epub")
        return subprocess.CompletedProcess(command, 0, "", "")

    result = convert_markdown(
        source,
        title="Guide",
        author="Author",
        config=reading_config(output_dir=tmp_path / "out"),
        runner=fake_runner,
    )
    assert result.converted
    assert result.output and result.output.read_bytes() == b"epub"
    assert source.read_text(encoding="utf-8").startswith("# Guide")
    metadata = json.loads(result.metadata.read_text(encoding="utf-8"))
    assert metadata["title"] == "Guide"
    assert metadata["output"] == str(result.output)
    assert "--toc" in calls[0]
    assert "--resource-path" in calls[0]


def test_markdown_failure_does_not_leave_epub(tmp_path: Path) -> None:
    source = tmp_path / "guide.md"
    source.write_text("# Guide\n", encoding="utf-8")

    def fake_runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 2, "", "bad markdown")

    with pytest.raises(ReadingError, match="bad markdown"):
        convert_markdown(
            source,
            config=reading_config(output_dir=tmp_path / "out"),
            runner=fake_runner,
        )
    assert not list((tmp_path / "out").glob("*.epub"))
    assert list((tmp_path / "out").glob("*.json"))


def test_validate_epub_distinguishes_unavailable_and_failure(tmp_path: Path) -> None:
    epub = tmp_path / "book.epub"
    epub.write_bytes(b"epub")
    assert validate_epub(epub, executable=None) == "unavailable"

    def fake_runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "invalid")

    assert validate_epub(epub, executable="epubcheck", runner=fake_runner) == "failed"


def test_synthetic_documentation_fixture_has_ordered_structure() -> None:
    first = (FIXTURE / "chapter-one.md").read_text(encoding="utf-8")
    second = (FIXTURE / "nested" / "chapter-two.md").read_text(encoding="utf-8")
    assert first.index("# Chapter One") < first.index("## Nested heading")
    assert "nested/chapter-two.md#cross-reference" in first
    assert "images/diagram.svg" in first
    assert "```python" in first
    assert "| Name | Value |" in first
    assert "../chapter-one.md" in second


def test_article_rejects_non_http_urls(tmp_path: Path) -> None:
    with pytest.raises(ReadingError, match="http or https"):
        reading._fetch_url("file:///etc/passwd", reading_config(output_dir=tmp_path))


def test_article_remote_images_are_reported_and_not_fetched() -> None:
    markdown, warnings = reading._sanitize_article_markdown(
        "Text\n\n![remote](https://example.test/image.png)\n\n![local](images/a.png)"
    )
    assert "https://example.test/image.png" not in markdown
    assert "![local](images/a.png)" in markdown
    assert warnings == ["remote image omitted from EPUB: https://example.test/image.png"]


def test_markdown_unresolved_anchors_are_reported(tmp_path: Path) -> None:
    source = tmp_path / "fixture.md"
    source.write_text("# Present\n\n[missing](#absent)\n", encoding="utf-8")
    staged, warnings, workspace = reading._prepare_markdown(source)
    try:
        assert "[missing](#absent)" not in staged.read_text(encoding="utf-8")
        assert warnings == ["local anchor omitted from single-file EPUB: #absent"]
    finally:
        workspace.cleanup()


def test_article_conversion_records_final_source(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        reading,
        "_fetch_url",
        lambda url, config: ("<article>ignored</article>", "https://example.test/final"),
    )
    monkeypatch.setattr(
        reading,
        "_extract_article",
        lambda html, url: ("# Article\n\nUseful text.", {"title": "Article"}),
    )

    def fake_runner(command, **kwargs):
        output = Path(command[command.index("--output") + 1])
        output.write_bytes(b"epub")
        return subprocess.CompletedProcess(command, 0, "", "")

    result = reading.convert_article(
        "https://example.test/start",
        config=reading_config(output_dir=tmp_path / "out"),
        runner=fake_runner,
    )
    assert result.source == "https://example.test/final"
    metadata = json.loads(result.metadata.read_text(encoding="utf-8"))
    assert metadata["source"] == "https://example.test/final"


X3_FIXTURE = Path(__file__).parent / "fixtures" / "reading" / "x3_technical" / "guide.md"


def test_x3_fixture_contains_required_elements() -> None:
    text = X3_FIXTURE.read_text(encoding="utf-8")
    assert "```mermaid" in text
    assert "flowchart LR" in text
    assert "sequenceDiagram" in text
    assert "````markdown" in text
    assert "images/diagram.svg" in text
    assert (X3_FIXTURE.parent / "images" / "diagram.svg").is_file()
    assert "| Component | Role | Status |" in text
    assert "| Stage | Input | Pre-render |" in text
    assert "[Jump to Target Section](#target-section)" in text
    assert "{#target-section}" in text
    assert "α ≤ β → γ" in text
    assert "日本語" in text
    assert "```{python}" in text


def test_x3_profile_converts_with_stubbed_mmdc_and_quarto_without_colliding(
    tmp_path: Path,
) -> None:
    source = tmp_path / "doc.md"
    original = X3_FIXTURE.read_text(encoding="utf-8")
    source.write_text(original, encoding="utf-8")
    assets_dir = tmp_path / "images"
    assets_dir.mkdir()
    (assets_dir / "diagram.svg").write_text("<svg/>", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_runner(command, **kwargs):
        calls.append(command)
        assert kwargs["shell"] is False
        if command[0] == "mmdc":
            out_png = Path(command[command.index("-o") + 1])
            out_png.write_bytes(b"png")
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[0].endswith("quarto"):
            workspace = Path(kwargs["cwd"])
            qmd = workspace / command[command.index("render") + 1]
            staged_text = qmd.read_text(encoding="utf-8")
            assert "[Jump to Target Section](#target-section)" in staged_text
            assert "![Mermaid diagram 1](mermaid_1.png)" in staged_text
            assert "![Mermaid diagram 2](mermaid_2.png)" in staged_text
            assert "X[Example] --> Y[Unrendered]" in staged_text
            assert "```{python}" in staged_text
            assert (qmd.parent / "x3.css").is_file()
            out_name = command[command.index("--output") + 1]
            (qmd.parent / out_name).write_bytes(b"x3-epub")
            return subprocess.CompletedProcess(command, 0, "", "")
        out_epub = Path(command[command.index("--output") + 1])
        out_epub.write_bytes(b"default-epub")
        return subprocess.CompletedProcess(command, 0, "", "")

    out_dir = tmp_path / "out"
    default_res = convert_markdown(
        source, title="Doc", config=reading_config(output_dir=out_dir), runner=fake_runner
    )
    x3_res = convert_markdown(
        source,
        title="Doc",
        profile="x3",
        config=reading_config(output_dir=out_dir, quarto="quarto", mmdc="mmdc"),
        runner=fake_runner,
    )
    assert x3_res.converted
    assert x3_res.profile == "x3"
    assert x3_res.output is not None and x3_res.output != default_res.output
    assert x3_res.output.read_bytes() == b"x3-epub"
    assert source.read_text(encoding="utf-8") == original
    mmdc_calls = [c for c in calls if c[0] == "mmdc"]
    quarto_calls = [c for c in calls if c[0].endswith("quarto")]
    assert len(mmdc_calls) == 2
    assert len(quarto_calls) == 1
    assert "--no-execute" in quarto_calls[0]
    meta = json.loads(x3_res.metadata.read_text(encoding="utf-8"))
    assert meta["profile"] == "x3"
    assert len(meta["tool_results"]["mmdc"]) == 2
    assert meta["tool_results"]["quarto"]["returncode"] == 0


def test_x3_profile_handles_missing_tool_timeout_malformed_and_nonzero_exit(
    tmp_path: Path,
) -> None:
    source = tmp_path / "doc.md"
    source.write_text("# Title\n\n```mermaid\nbad\n```\n", encoding="utf-8")
    out_dir = tmp_path / "out"

    with pytest.raises(ReadingError, match="unsupported reading profile"):
        convert_markdown(source, profile="unknown", config=reading_config(output_dir=out_dir))

    def missing_runner(command, **kwargs):
        raise FileNotFoundError(command[0])

    with pytest.raises(ReadingError, match="required tool is not installed"):
        convert_markdown(
            source,
            profile="x3",
            config=reading_config(output_dir=out_dir, mmdc="mmdc"),
            runner=missing_runner,
        )
    assert not list(out_dir.glob("*.epub"))

    def timeout_runner(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 5)

    with pytest.raises(ReadingError, match="timed out"):
        convert_markdown(
            source,
            profile="x3",
            config=reading_config(output_dir=out_dir, mmdc="mmdc"),
            runner=timeout_runner,
        )
    assert not list(out_dir.glob("*.epub"))

    def malformed_mmdc_runner(command, **kwargs):
        assert command[0] == "mmdc"
        return subprocess.CompletedProcess(command, 1, "", "Parse error on line 2")

    with pytest.raises(ReadingError, match="Mermaid diagram #1 failed: Parse error on line 2"):
        convert_markdown(
            source,
            profile="x3",
            config=reading_config(output_dir=out_dir, mmdc="mmdc"),
            runner=malformed_mmdc_runner,
        )
    assert not list(out_dir.glob("*.epub"))

    def quarto_fail_runner(command, **kwargs):
        if command[0] == "mmdc":
            Path(command[command.index("-o") + 1]).write_bytes(b"png")
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 2, "", "quarto render failed")

    with pytest.raises(ReadingError, match="quarto render failed"):
        convert_markdown(
            source,
            profile="x3",
            config=reading_config(output_dir=out_dir, mmdc="mmdc", quarto="quarto"),
            runner=quarto_fail_runner,
        )
    assert not list(out_dir.glob("*.epub"))


def test_x3_cli_help_shows_profile_option() -> None:
    from typer.testing import CliRunner

    from homeops.cli import app

    res = CliRunner().invoke(app, ["reading", "markdown", "--help"])
    assert res.exit_code == 0
    assert "--profile" in res.output
