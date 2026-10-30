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
