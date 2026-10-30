from __future__ import annotations

import hashlib
import json
import os
import re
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
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    validation_status: str = "not-requested"
    compatibility_status: str = "unverified"
    tool_results: dict[str, Any] = field(default_factory=dict)


def reading_config(
    *,
    output_dir: Path | None = None,
    pandoc: str = "pandoc",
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
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    command = [executable, *args]
    try:
        return runner(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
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


def convert_markdown(
    source: Path,
    *,
    title: str | None = None,
    author: str | None = None,
    config: ReadingConfig | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> ConversionResult:
    config = config or reading_config()
    source = _validate_source(source)
    title = title or source.stem.replace("-", " ").replace("_", " ").title()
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
