from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .state import atomic_json, default_root


class ReadingError(ValueError):
    """Raised when a reading conversion cannot be completed safely."""


@dataclass(frozen=True)
class ReadingConfig:
    output_dir: Path
    pandoc: str = "pandoc"
    quarto: str = "quarto"
    mmdc: str = "mmdc"
    epubcheck: str | None = None
    timeout: float = 20.0
    max_download_bytes: int = 10_000_000
    max_asset_bytes: int = 5_000_000
    max_redirects: int = 5


@dataclass(frozen=True)
class ConversionRequest:
    source: Path | None = None
    url: str | None = None
    title: str | None = None
    author: str | None = None
    output_dir: Path | None = None
    overwrite: bool = False


@dataclass
class ConversionResult:
    converted: bool
    output: Path | None
    metadata: Path | None
    title: str
    source: str
    profile: str | None = None
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    validation_status: str = "not-requested"
    compatibility_status: str = "unverified"
    tool_results: dict[str, Any] = field(default_factory=dict)


def reading_config(
    *,
    output_dir: Path | None = None,
    pandoc: str = "pandoc",
    quarto: str = "quarto",
    mmdc: str = "mmdc",
    epubcheck: str | None = None,
    timeout: float = 20.0,
    max_download_bytes: int = 10_000_000,
    max_asset_bytes: int = 5_000_000,
    max_redirects: int = 5,
) -> ReadingConfig:
    if timeout <= 0 or max_download_bytes <= 0 or max_asset_bytes <= 0 or max_redirects < 0:
        raise ReadingError("reading limits must be positive (redirects may be zero)")
    return ReadingConfig(
        output_dir=(output_dir or default_root() / "reading").expanduser().resolve(),
        pandoc=pandoc,
        quarto=quarto,
        mmdc=mmdc,
        epubcheck=epubcheck,
        timeout=timeout,
        max_download_bytes=max_download_bytes,
        max_asset_bytes=max_asset_bytes,
        max_redirects=max_redirects,
    )


def slugify(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return value or "untitled"


def output_path(
    title: str,
    source: str,
    config: ReadingConfig,
    *,
    options: dict[str, Any] | None = None,
    overwrite: bool = False,
) -> Path:
    fingerprint = hashlib.sha256(
        json.dumps({"source": source, "options": options or {}}, sort_keys=True).encode()
    ).hexdigest()[:10]
    target = config.output_dir / f"{slugify(title)}-{fingerprint}.epub"
    if overwrite or not target.exists():
        return target
    counter = 2
    while True:
        candidate = target.with_name(f"{target.stem}-{counter}{target.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def run_tool(
    executable: str,
    args: list[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    command = [executable, *args]
    kwargs: dict[str, Any] = {
        "check": False,
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "shell": False,
    }
    if cwd is not None:
        kwargs["cwd"] = cwd
    try:
        return runner(command, **kwargs)
    except FileNotFoundError as exc:
        raise ReadingError(f"required tool is not installed: {executable}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ReadingError(f"tool timed out after {timeout:g}s: {executable}") from exc
    except OSError as exc:
        raise ReadingError(f"could not run {executable}: {exc}") from exc


def tool_version(executable: str, *, timeout: float) -> str:
    result = run_tool(executable, ["--version"], timeout=timeout)
    if result.returncode:
        raise ReadingError(
            f"could not inspect {executable}: {result.stderr.strip() or result.returncode}"
        )
    return (result.stdout or result.stderr).splitlines()[0].strip()


def _validate_source(source: Path) -> Path:
    source = source.expanduser().resolve()
    if not source.is_file():
        raise ReadingError(f"Markdown source does not exist or is not a file: {source}")
    if not os.access(source, os.R_OK):
        raise ReadingError(f"Markdown source is not readable: {source}")
    return source


def _prepare_markdown(source: Path) -> tuple[Path, list[str], tempfile.TemporaryDirectory[str]]:
    content = source.read_text(encoding="utf-8")
    warnings: list[str] = []
    def replace_link(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        parsed = urllib.parse.urlparse(target)
        if parsed.scheme:
            return match.group(0)
        if target.startswith("#"):
            warnings.append(f"local anchor omitted from single-file EPUB: {target}")
            return label
        reference = (source.parent / parsed.path).resolve()
        if reference.suffix.lower() in {".md", ".markdown"}:
            warnings.append(f"chapter link omitted from single-file EPUB: {target}")
            return label
        if not reference.is_file():
            warnings.append(f"unresolved local link: {target}")
            return label
        return match.group(0)

    def replace_image(match: re.Match[str]) -> str:
        alt, target = match.group(1), match.group(2)
        parsed = urllib.parse.urlparse(target)
        if parsed.scheme or target.startswith("#"):
            return match.group(0)
        if not (source.parent / parsed.path).resolve().is_file():
            warnings.append(f"unresolved local image: {target}")
            return alt
        return match.group(0)

    content = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[^)]*)?\)", replace_image, content)
    content = re.sub(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)(?:\s+[^)]*)?\)", replace_link, content)
    workspace = tempfile.TemporaryDirectory(prefix="homeops-reading-markdown-")
    staged = Path(workspace.name) / source.name
    staged.write_text(content, encoding="utf-8")
    return staged, warnings, workspace


def _write_metadata(result: ConversionResult, output_dir: Path) -> Path:
    metadata = (
        result.output.with_suffix(".json")
        if result.output is not None
        else output_dir / f"{slugify(result.title)}-failure.json"
    )
    payload = asdict(result)
    payload["output"] = str(result.output) if result.output else None
    payload["metadata"] = str(metadata)
    atomic_json(metadata, payload)
    return metadata


_X3_CSS = """body {
  margin: 0.5em;
  line-height: 1.45;
}
h1, h2, h3, h4, h5, h6 {
  line-height: 1.25;
  margin-top: 1.1em;
  margin-bottom: 0.4em;
}
pre, code {
  white-space: pre-wrap;
  word-break: break-word;
}
img, svg {
  max-width: 100%;
  height: auto;
}
table {
  border-collapse: collapse;
  max-width: 100%;
}
th, td {
  border: 1px solid #999;
  padding: 0.25em 0.4em;
  vertical-align: top;
}
"""


def _resolve_executable(executable: str, fallbacks: tuple[str, ...] = ()) -> str:
    """Resolve an executable from PATH or known macOS fallback locations."""
    if shutil.which(executable):
        return executable
    for candidate in fallbacks:
        if os.access(candidate, os.X_OK):
            return candidate
    return executable


def _strip_frontmatter(content: str) -> str:
    """Remove leading YAML frontmatter so staged Quarto metadata remains controlled."""
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return content
    for idx in range(1, len(lines)):
        if lines[idx].strip() in {"---", "..."}:
            return "".join(lines[idx + 1 :])
    return content


def _pandoc_heading_slug(text: str) -> str:
    """Approximate Pandoc's auto_identifiers slug for a heading line."""
    cleaned = re.sub(r"`([^`]*)`", r"\1", text)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", cleaned)
    cleaned = re.sub(r"[^\w\s-]", "", cleaned.lower())
    cleaned = re.sub(r"\s+", "-", cleaned).strip("-")
    cleaned = re.sub(r"^[^a-z]+", "", cleaned)
    return cleaned or "section"


def _collect_heading_anchors(content: str) -> set[str]:
    """Collect explicit and Pandoc-style heading anchor IDs outside code fences."""
    anchors: set[str] = set()
    seen_slugs: dict[str, int] = {}
    fence: tuple[str, int] | None = None
    for line in content.splitlines():
        fence_match = re.match(r"^(`{3,}|~{3,})", line)
        if fence_match:
            marker = fence_match.group(1)
            if fence is None:
                fence = (marker[0], len(marker))
                continue
            if marker[0] == fence[0] and len(marker) >= fence[1] and line.strip() == marker:
                fence = None
                continue
        if fence is not None:
            continue
        heading_match = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if not heading_match:
            continue
        raw = heading_match.group(1)
        explicit = re.search(r"\{#([A-Za-z0-9_.:-]+)\}\s*$", raw)
        if explicit:
            anchors.add(explicit.group(1))
            raw = raw[: explicit.start()].strip()
        base = _pandoc_heading_slug(raw)
        count = seen_slugs.get(base, 0)
        seen_slugs[base] = count + 1
        anchors.add(base if count == 0 else f"{base}-{count}")
    return anchors


def _render_top_level_mermaid(
    content: str,
    workspace: Path,
    *,
    config: ReadingConfig,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> tuple[str, list[dict[str, Any]]]:
    """Render top-level Mermaid fences to staged PNGs while leaving nested examples literal."""
    lines = content.splitlines(keepends=True)
    out_lines: list[str] = []
    mmdc_exec = _resolve_executable(config.mmdc)
    rendered: list[dict[str, Any]] = []
    outer_fence: tuple[str, int] | None = None
    i = 0
    diagram_idx = 0
    while i < len(lines):
        line = lines[i]
        if outer_fence is None:
            mermaid_match = re.match(r"^(`{3,}|~{3,})\s*mermaid\s*$", line)
            if mermaid_match:
                marker = mermaid_match.group(1)
                fchar, flen = marker[0], len(marker)
                i += 1
                body: list[str] = []
                while i < len(lines):
                    if re.match(rf"^{re.escape(fchar)}{{{flen},}}\s*$", lines[i]):
                        i += 1
                        break
                    body.append(lines[i])
                    i += 1
                diagram_idx += 1
                mmd_path = workspace / f"mermaid_{diagram_idx}.mmd"
                png_path = workspace / f"mermaid_{diagram_idx}.png"
                mmd_path.write_text("".join(body), encoding="utf-8")
                completed = run_tool(
                    mmdc_exec,
                    ["-i", str(mmd_path), "-o", str(png_path), "-t", "neutral", "-b", "white"],
                    timeout=config.timeout,
                    runner=runner,
                )
                rendered.append(
                    {
                        "diagram": diagram_idx,
                        "returncode": completed.returncode,
                        "stderr": completed.stderr.strip(),
                    }
                )
                if completed.returncode != 0:
                    detail = (
                        completed.stderr.strip()
                        or completed.stdout.strip()
                        or f"mmdc exited {completed.returncode}"
                    )
                    raise ReadingError(f"Mermaid diagram #{diagram_idx} failed: {detail}")
                out_lines.append(f"![Mermaid diagram {diagram_idx}]({png_path.name})\n")
                continue
            other_fence = re.match(r"^(`{3,}|~{3,})", line)
            if other_fence:
                marker = other_fence.group(1)
                outer_fence = (marker[0], len(marker))
        else:
            fchar, flen = outer_fence
            if re.match(rf"^{re.escape(fchar)}{{{flen},}}\s*$", line):
                outer_fence = None
        out_lines.append(line)
        i += 1
    return "".join(out_lines), rendered


def _prepare_x3_markdown(
    source: Path,
    workspace: Path,
    *,
    title: str,
    author: str | None,
    config: ReadingConfig,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> tuple[Path, list[str], list[dict[str, Any]]]:
    """Stage an X3 .qmd document, pre-render Mermaid, preserve valid anchors, and copy local assets."""
    content = _strip_frontmatter(source.read_text(encoding="utf-8"))
    heading_anchors = _collect_heading_anchors(content)
    warnings: list[str] = []
    assets_dir = workspace / "assets"
    assets_dir.mkdir(exist_ok=True)
    asset_counter = 0

    def replace_image(match: re.Match[str]) -> str:
        nonlocal asset_counter
        alt, target = match.group(1), match.group(2)
        parsed = urllib.parse.urlparse(target)
        if parsed.scheme in {"http", "https"}:
            warnings.append(f"remote image omitted from EPUB: {target}")
            return alt
        if parsed.scheme or target.startswith("#"):
            return match.group(0)
        reference = (source.parent / parsed.path).resolve()
        if not reference.is_file():
            warnings.append(f"unresolved local image: {target}")
            return alt
        if reference.stat().st_size > config.max_asset_bytes:
            warnings.append(f"local image exceeds asset size limit: {target}")
            return alt
        asset_counter += 1
        staged_asset = assets_dir / f"asset_{asset_counter}_{reference.name}"
        shutil.copy2(reference, staged_asset)
        return f"![{alt}](assets/{staged_asset.name})"

    def replace_link(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        parsed = urllib.parse.urlparse(target)
        if parsed.scheme:
            return match.group(0)
        if target.startswith("#"):
            if target[1:] in heading_anchors:
                return match.group(0)
            warnings.append(f"local anchor omitted from single-file EPUB: {target}")
            return label
        reference = (source.parent / parsed.path).resolve()
        if reference.suffix.lower() in {".md", ".markdown"}:
            warnings.append(f"chapter link omitted from single-file EPUB: {target}")
            return label
        if not reference.is_file():
            warnings.append(f"unresolved local link: {target}")
            return label
        return match.group(0)

    content = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[^)]*)?\)", replace_image, content)
    content = re.sub(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)(?:\s+[^)]*)?\)", replace_link, content)
    content, mmdc_results = _render_top_level_mermaid(
        content, workspace, config=config, runner=runner
    )

    css_path = workspace / "x3.css"
    css_path.write_text(_X3_CSS, encoding="utf-8")
    yaml_lines = [
        "---",
        f"title: {json.dumps(title)}",
        'lang: "en-US"',
        "toc: true",
        "toc-depth: 3",
        f"css: {css_path.name}",
    ]
    if author:
        yaml_lines.append(f"author: {json.dumps(author)}")
    yaml_lines.extend(["---", ""])
    staged_qmd = workspace / f"{source.stem}.qmd"
    staged_qmd.write_text("\n".join(yaml_lines) + content, encoding="utf-8")
    return staged_qmd, warnings, mmdc_results


def _convert_markdown_x3(
    source: Path,
    *,
    title: str,
    author: str | None,
    config: ReadingConfig,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> ConversionResult:
    """Convert one local Markdown file to an X3-oriented EPUB via mmdc and Quarto --no-execute."""
    output = output_path(
        title,
        str(source),
        config,
        options={"title": title, "author": author or "", "profile": "x3"},
    )
    config.output_dir.mkdir(parents=True, exist_ok=True)
    result = ConversionResult(True, output, None, title, str(source), profile="x3")
    quarto_exec = _resolve_executable(config.quarto, ("/Applications/quarto/bin/quarto",))

    with tempfile.TemporaryDirectory(prefix="homeops-reading-x3-") as tmpdir:
        workspace = Path(tmpdir)
        try:
            staged_qmd, warnings, mmdc_results = _prepare_x3_markdown(
                source, workspace, title=title, author=author, config=config, runner=runner
            )
            result.warnings = warnings
            result.tool_results["mmdc"] = mmdc_results
            staged_epub = workspace / output.name
            args = [
                "render",
                staged_qmd.name,
                "--to",
                "epub",
                "--no-execute",
                "--output",
                staged_epub.name,
            ]
            completed = run_tool(
                quarto_exec, args, timeout=config.timeout, cwd=workspace, runner=runner
            )
            result.tool_results["quarto"] = {
                "returncode": completed.returncode,
                "stderr": completed.stderr.strip(),
            }
            if completed.returncode:
                detail = (
                    completed.stderr.strip()
                    or completed.stdout.strip()
                    or f"quarto exited {completed.returncode}"
                )
                raise ReadingError(detail)
            if not staged_epub.is_file():
                raise ReadingError(f"quarto did not produce expected EPUB: {staged_epub.name}")
            shutil.move(str(staged_epub), str(output))
        except ReadingError as exc:
            result.converted = False
            result.output = None
            result.error = str(exc)
            result.metadata = _write_metadata(result, config.output_dir)
            if output.exists():
                output.unlink()
            raise

    result.metadata = _write_metadata(result, config.output_dir)
    return result


def convert_markdown(
    source: Path,
    *,
    title: str | None = None,
    author: str | None = None,
    profile: str | None = None,
    config: ReadingConfig | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> ConversionResult:
    if profile is not None and profile != "x3":
        raise ReadingError(f"unsupported reading profile: {profile}")
    config = config or reading_config()
    source = _validate_source(source)
    title = title or source.stem.replace("-", " ").replace("_", " ").title()
    if profile == "x3":
        return _convert_markdown_x3(
            source, title=title, author=author, config=config, runner=runner
        )
    output = output_path(
        title,
        str(source),
        config,
        options={"title": title, "author": author or ""},
    )
    config.output_dir.mkdir(parents=True, exist_ok=True)
    staged, warnings, workspace = _prepare_markdown(source)
    args = [
        str(staged),
        "--from=markdown",
        "--to=epub3",
        "--toc",
        "--resource-path",
        str(source.parent),
        "--metadata",
        f"title={title}",
        "--metadata",
        "lang=en-US",
        "--output",
        str(output),
    ]
    if author:
        args.extend(["--metadata", f"author={author}"])
    result = ConversionResult(True, output, None, title, str(source), warnings=warnings)
    try:
        completed = run_tool(config.pandoc, args, timeout=config.timeout, runner=runner)
    finally:
        workspace.cleanup()
    result.tool_results["pandoc"] = {
        "returncode": completed.returncode,
        "stderr": completed.stderr.strip(),
    }
    if completed.returncode:
        result.converted = False
        result.error = completed.stderr.strip() or f"pandoc exited {completed.returncode}"
        result.metadata = _write_metadata(result, config.output_dir)
        if output.exists():
            output.unlink()
        raise ReadingError(result.error)
    result.metadata = _write_metadata(result, config.output_dir)
    return result


def _fetch_url(url: str, config: ReadingConfig) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ReadingError("article URL must use http or https")
    request = urllib.request.Request(url, headers={"User-Agent": "HomeOps reading/1"})
    opener = urllib.request.build_opener(_BoundedRedirectHandler(config.max_redirects))
    try:
        with opener.open(request, timeout=config.timeout) as response:
            length = response.headers.get("Content-Length")
            if length and int(length) > config.max_download_bytes:
                raise ReadingError("article response exceeds configured download limit")
            data = response.read(config.max_download_bytes + 1)
            if len(data) > config.max_download_bytes:
                raise ReadingError("article response exceeds configured download limit")
            charset = response.headers.get_content_charset() or "utf-8"
            return data.decode(charset, errors="replace"), response.geturl()
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ReadingError(f"could not fetch article: {exc}") from exc


class _BoundedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, maximum: int) -> None:
        super().__init__()
        self.maximum = maximum
        self.count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.count += 1
        if self.count > self.maximum:
            raise ReadingError("article exceeded configured redirect limit")
        if urllib.parse.urlparse(newurl).scheme not in {"http", "https"}:
            raise ReadingError("article redirect must remain on http or https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _extract_article(html: str, url: str) -> tuple[str, dict[str, Any]]:
    try:
        import trafilatura
    except ImportError as exc:
        raise ReadingError(
            "Trafilatura is required for article conversion; install it in the workstation environment"
        ) from exc
    extracted = trafilatura.extract(
        html,
        url=url,
        output_format="markdown",
        include_links=True,
        include_images=True,
        include_tables=True,
        with_metadata=True,
    )
    if not extracted:
        raise ReadingError("Trafilatura extracted no usable primary article content")
    if isinstance(extracted, str):
        return extracted, {}
    return extracted.text, {
        "title": extracted.title,
        "author": extracted.author,
        "date": extracted.date,
    }


def _sanitize_article_markdown(markdown: str) -> tuple[str, list[str]]:
    warnings: list[str] = []

    def replace_image(match: re.Match[str]) -> str:
        target = match.group(2)
        if urllib.parse.urlparse(target).scheme in {"http", "https"}:
            warnings.append(f"remote image omitted from EPUB: {target}")
            return match.group(1)
        return match.group(0)

    sanitized = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+[^)]*)?\)", replace_image, markdown)
    return sanitized, warnings


def convert_article(
    url: str,
    *,
    title: str | None = None,
    author: str | None = None,
    config: ReadingConfig | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> ConversionResult:
    config = config or reading_config()
    html, final_url = _fetch_url(url, config)
    markdown, extracted_metadata = _extract_article(html, final_url)
    markdown, asset_warnings = _sanitize_article_markdown(markdown)
    title = title or extracted_metadata.get("title") or urllib.parse.urlparse(final_url).netloc
    author = author or extracted_metadata.get("author")
    with tempfile.TemporaryDirectory(prefix="homeops-reading-") as directory:
        source = Path(directory) / "article.md"
        source.write_text(f"[Original source]({final_url})\n\n{markdown}", encoding="utf-8")
        result = convert_markdown(
            source, title=title, author=author, config=config, runner=runner
        )
    result.source = final_url
    result.warnings.extend(asset_warnings)
    result.metadata = _write_metadata(result, config.output_dir)
    return result


def validate_epub(
    epub: Path,
    *,
    executable: str | None,
    timeout: float = 60.0,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    epub = epub.expanduser().resolve()
    if not epub.is_file():
        raise ReadingError(f"EPUB does not exist: {epub}")
    if not executable:
        return "unavailable"
    completed = run_tool(executable, [str(epub)], timeout=timeout, runner=runner)
    if completed.returncode == 0:
        return "passed"
    return "failed"
