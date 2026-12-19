# HomeOps

HomeOps is a modular personal operations monorepo for reusable CLI utilities,
automation workflows, device integrations, validation, and other personal
operations. Each capability uses shared HomeOps tooling rather than a
separate repository. The Android media cleanup workflow below is the initial module,
not the definition of HomeOps as a whole.

## Status

The Python 3.12+ CLI verifies videos already transferred manually with LocalSend.
Verification uses scoped inventory, SHA-256 matching,
and managed JSON/text reports. Cleanup remains fail-closed, defaults to
dry-run, and requires explicit acknowledgement before permanent deletion.

## Setup

### Responsibilities and dependencies

HomeOps declares Python package dependencies in `pyproject.toml`. The published
[mac-dotfiles integration](https://github.com/c-luu/mac-dotfiles) owns optional
workstation dependencies and the end-user installer:

- HomeOps does not install Homebrew packages, change USB debugging
  authorization, or alter device permissions.
- The end-user CLI is installed with `uv tool` into an isolated environment;
  no source checkout or routine virtual-environment activation is required.

The current workflow requires Python 3.12+, the Homebrew
`android-platform-tools` cask (Android SDK Platform-Tools, which provides
`adb`), a USB-connected Pixel with USB debugging enabled, and a readable
LocalSend backup directory.

From your mac-dotfiles checkout, select the optional prerequisites and run its
installer:

```bash
brew bundle install --no-upgrade --file=Brewfile.homeops
./scripts/install-homeops.sh
```

`Brewfile.homeops` declares `uv` and `android-platform-tools`. The single reviewed
immutable HomeOps revision lives in mac-dotfiles' `homeops-version`; it is not
duplicated here. The installer uses an isolated `uv tool` environment and checks
the installed Git revision. Matching installations are kept; replacing a
different or unverifiable installation requires an explicit
`./scripts/install-homeops.sh --upgrade`. The installation marker alone is not
proof of the installed revision. Chezmoi does not run this installer automatically.

### Developer setup

Only contributors working from a HomeOps source checkout need an editable
virtual environment:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
homeops --help
```

If the Mac uses another supported Python executable, substitute it for
`python3.12`; do not reuse a `.venv` created on another machine.

## Local EPUB reading

HomeOps can create portable EPUBs locally without a server. Pandoc is required
for Markdown conversion; article conversion additionally requires Trafilatura.
These workstation tools are intentionally optional and should be installed and
owned by the `mac-dotfiles` workstation bootstrap rather than by HomeOps.

Convert a Markdown document while preserving headings, a table of contents,
relative images, code blocks, and optional metadata:

```bash
homeops reading markdown ./docs/architecture.md \
  --title "Architecture Notes" \
  --author "HomeOps" \
  --output-dir "$HOME/Library/Application Support/HomeOps/reading"
```

For dense technical documents targeted at the XTEINK X3 (CrossPoint Reader),
use the optional `--profile x3` mode. It pre-renders top-level `mermaid`
fences to high-contrast PNGs with `mmdc` (Mermaid CLI) and renders the staged
`.qmd` to a reflowable EPUB with `quarto --no-execute` and minimal CSS,
preserving the original Markdown file, valid same-document heading-anchor
links, semantic table text, and offline execution:

```bash
homeops reading markdown ./docs/architecture.md \
  --profile x3 \
  --title "Architecture Notes" \
  --output-dir "$HOME/Library/Application Support/HomeOps/reading"
```

`--profile x3` requires optional workstation tools (`quarto`, `mmdc`, and its
Puppeteer headless browser) declared in `mac-dotfiles` rather than as HomeOps
Python dependencies. Omit `--profile` to keep the default Pandoc path. Profile
outputs use a distinct filename fingerprint so they do not overwrite or collide
with default exports.

Convert one explicitly selected article URL:

```bash
homeops reading article "https://example.com/article" \
  --output-dir "$HOME/Library/Application Support/HomeOps/reading"
```

The commands never overwrite an existing EPUB implicitly. They write a
collision-safe `.epub` filename and a JSON sidecar containing source
provenance, metadata, tool results, and warnings. Local Markdown conversion
does not require network access. Remote article conversion is bounded by
timeouts, response and asset limits, and redirect limits; it does not crawl
websites or execute downloaded scripts. A fetch or extraction failure does not
produce a successful EPUB.

EPUBCheck is optional and independent of conversion:

```bash
homeops reading validate ./book.epub --epubcheck /path/to/epubcheck
```

Validation reports standards conformance only. It does not establish rendering
compatibility with CrossPoint, the XTEINK X3, or any other reader; that requires
separate testing on the target device. A DRM-free Project Gutenberg EPUB can
be inspected with the same validation command, while OWASP RAD-TM Markdown and
the DORA and receipt-printer articles can be supplied as local or explicitly
selected acceptance inputs. Do not commit downloaded books, article content,
generated EPUBs, sidecars, or private paths.

### Physical X3 acceptance checklist

Conversion success and EPUBCheck pass status are separate from physical-device
acceptance. Before considering an X3 export verified:

1. Validate the EPUB with `homeops reading validate` (if `epubcheck` is installed).
2. Inspect the EPUB in Calibre's ebook viewer for TOC destinations, same-document
   anchor jumps, embedded Mermaid PNGs, local images, tables, and code wrapping.
3. Transfer the EPUB to the target XTEINK X3 via the CrossPoint workflow and
   confirm that TOC entries navigate to the intended sections and that body text,
   diagrams, tables, and code are readable at normal reading settings.

### Future documentation books

A later workflow will accept an explicit manifest of ordered Markdown chapters,
including nested documentation directories, relative images, and internal
cross-references. It will warn about unresolved references and evaluate
optional Mermaid rendering only after confirming Pandoc is insufficient. The
MVP does not recursively crawl repositories or publish an entire repository by
default.

## Pixel LocalSend verification and cleanup

This is the setup and operating procedure for the initial Android module. It
is intentionally separate from the general HomeOps description so future
operations tools can add their own workflows without making Android a
top-level assumption.

### Read-only first run on a Mac mini or laptop

After installation, connect and unlock the Pixel and authorize USB debugging
yourself. Leave `delete_mode = "disabled"` while checking the workflow:

```bash
homeops doctor
```

With exactly one authorized device, doctor checks the raw ADB shell, shared-storage
path handling/NUL framing, Android stat output, and SHA-256 stdin format. It
reads metadata from an available system executable and hashes only a fixed test
string on stdin. It does not read system-file contents, hash or change your
videos, or require `/system/build.prop` to be readable. Unavailable metadata
candidates are skipped; if no candidate works, the probe reports failure rather
than claiming compatibility. Diagnostics include the failed operation, exit code,
and available stderr; malformed protocol output is reported separately.

If this Mac has no HomeOps profile yet, use the one-time setup below with the
**existing folder already configured in LocalSend**. Setup writes local TOML
configuration only. If a profile already exists, inspect that local config and
keep its destination and disabled deletion policy instead of overwriting it.

Manually select Pixel videos, transfer them through LocalSend, and wait for
their Mac copies to arrive. Then run:

```bash
homeops android cleanup --dry-run
```

Review scope, matches, ambiguities, errors, eligible originals, and estimated
savings. This scans the whole destination, including older arrivals; optional
`--within received-videos` restricts candidates to that existing relative
subfolder. The mini and each laptop use their own local destination/profile.
This first-run path performs no Pixel deletion and never changes Mac media.

### One-time Pixel setup

Point setup at the existing directory that LocalSend already uses. Setup does
not create or initialize a backup destination:

```bash
homeops android setup \
  --destination "/existing/path/to/LocalSend/backup"
```

Setup discovers exactly one authorized device and writes a local TOML profile.
The destination is the directory populated by LocalSend. Device identifiers,
paths, reports, and plans remain local runtime data.

### Verify manually transferred videos

Select videos on the Pixel yourself and transfer them with LocalSend. Wait for
the files to arrive in its configured Mac destination. HomeOps does not initiate
transfers, manage backups, synchronize devices, or infer successful arrivals
from LocalSend's selected-file count. It never deletes Mac media.

Unlock the phone, connect it over USB, enable USB debugging, and accept the
authorization prompt. Then run:

```bash
homeops android backup verify
```

The default scope is the entire configured LocalSend destination, including
older arrivals, recursively. An explicit `recursive = false` profile scans
direct files only; the effective scope and depth are shown in review. To narrow
the scan to an existing subfolder, use `--within` relative to that destination:

```bash
homeops android backup verify --within received-videos
```

This selects a subtree; it does not track transfers or identify the latest
batch. Invalid, missing, escaping, or symlink scopes are rejected without
falling back to a broader scan. Pixel matching still covers every configured
Android root to detect duplicate originals outside the Mac subtree.

Supported video suffixes are `.mp4`, `.m4v`, `.mov`, `.mkv`, `.webm`, `.3gp`,
and `.3g2`, case-insensitively. Other suffixes (including partial-transfer
suffixes), empty files, symlinks, and non-regular entries are skipped with
reasons. Size narrows the search; only full SHA-256 and size equality prove
identity. Different filenames, including renamed originals, can match.

Review the managed JSON and text reports under
`~/Library/Application Support/HomeOps`. Exactly one local candidate and one
Pixel path per content group are required for eligibility. Duplicate content
on either side is ambiguous; no filename or inventory order selects a copy to
delete. Unmatched, unreadable, partial, or changed files remain ineligible.

Configured Android media directories are optional as to existence: a positively
proven absent directory is an informational skip. Permission errors,
unavailable storage, failed probes, and incomplete enumeration cannot be
treated as absence. Cleanup fails closed when missing evidence might conceal
an original or duplicate. Only configured shared-storage roots are inspected;
unrelated Pixel inventory never becomes eligible independently of a local file.

### Guided review and detailed reports

Verification progress appears on stderr in both guided cleanup and advanced
`android backup verify`. A normal terminal shows a live spinner, elapsed time,
the current root, metadata batch counts, Android and Mac SHA-256 file counts,
and completion. Redirected/noninteractive runs print progress lines instead.
Guided cleanup also shows its separate read-only plan revalidation. Detailed
reports and the existing summary remain available for scripts and review.

The verification checkpoint records the current phase, counts, update time,
and partial root coverage while inventory is running. Zero processed matches
during inventory is expected; inspect its `progress` field. `complete` remains
false until verification finishes. An interrupted checkpoint cannot authorize
cleanup, and failed inventory produces zero eligible actions.

After one-time setup, the routine entry point is:

```bash
homeops android cleanup
homeops android cleanup --within received-videos --dry-run
```

The whole destination is the default; `--within` selects an existing relative
subfolder. `--dry-run` always means review only. The command verifies fresh
files, persists a separate plan, validates it read-only, and presents review.
If permanent policy is enabled, an interactive run asks a default-No execution
question and then requires a separate typed acknowledgement such as
`DELETE 3 PIXEL VIDEOS PERMANENTLY`, using the reviewed eligible count.
Approval is bound to that exact plan and current profile. Declining either step,
EOF, cancellation, or a changed plan/profile prevents execution. Policy changes
are never made by a confirmation prompt.

Noninteractive guided runs verify and plan without prompting or deleting,
including when stdin contains `yes`. Use the existing advanced apply flags
for deliberate scripted execution. `--dry-run` never offers execution even in
an interactive terminal. A plan with no eligible sources produces no deletion
prompts. Detailed local authorization records are diagnostic history, not
reusable approval tokens.

Review shows scanned regular Mac files, supported videos, verified matches,
unmatched and ambiguous Mac videos, errors, skipped entries, deletion-eligible
Pixel originals, and estimated eligible bytes. File errors and inventory/root
errors are separate; proven absent optional directories are informational.
Estimated savings sum eligible Pixel file sizes once, not guaranteed Android
filesystem free-space recovery. A verified identity may still be ineligible
because coverage or another planning check failed.

The v2 JSON and text reports retain per-file paths, size/SHA-256 evidence,
reasons, source ambiguities, root coverage, run identity, completeness, and scope.
Plans bind to that run, the exact device, current profile and policy, scope/depth,
and a content fingerprint. Legacy v1 and incomplete reports/plans cannot
authorize deletion: rerun verification and planning. Operational artifacts stay
outside the LocalSend folder. Explicit `--config` keeps reports/plans with that
configuration's local state; advanced output overrides remain available.

### Inventory performance and timeouts

Android inventory still enumerates every configured root completely, including
files with renamed or unrelated extensions that might contain duplicate video
content. Successful parent-directory listings are reused within one inventory
run. Metadata is collected in batches of at most 512 paths and 32 KiB of UTF-8
path input, using one read-only ADB shell and one multi-file Toybox `stat` call
per batch. Paths remain stdin data; canonical-path and regular-file checks
still run for every file. Each metadata response must contain exactly one
valid record per requested path. Partial output, stderr, malformed records,
and failed commands mark root coverage incomplete. Hashing is skipped when
inventory evidence is incomplete.

File size limits hashing to possible LocalSend matches. SHA-256, duplicate
content detection across all configured roots, metadata checks around hashing,
and immediate pre-deletion validation of both copies are preserved. File
extensions are never used to discard potential Android duplicates.

The reproducible synthetic benchmark uses 20,000 regular files, 5,000 in each
of four roots, with ordinary-length filenames:

| Inventory implementation | Parent listings | Root enumerations | Metadata calls | Total ADB subprocesses |
| --- | ---: | ---: | ---: | ---: |
| Original per-file implementation | 4 | 4 | 20,000 | 20,008 |
| Batched implementation | 1 | 4 | 40 | 45 |

This is a measured 99.8% reduction in inventory subprocesses. Counts exclude
device discovery, candidate SHA-256 reads, and the separate plan revalidation.
Long paths can require more batches. Reproduce the inventory-only measurement
in the developer environment with `python tests/test_inventory_performance.py`;
it uses synthetic data and never contacts a device. The regression suite also
checks 118 Mac candidates against 20,000 Android files, including a renamed
duplicate outside the first root. Subprocess counts do not measure physical
Pixel hashing throughput.

ADB subprocess timeouts are explicit: 15 seconds for device discovery, 120
seconds per directory/metadata/protocol command, and 1,800 seconds per Android
SHA-256 read. Timeout errors identify the operation and limit. Partial output
is discarded and cannot establish coverage or a verified match. Check the
unlocked Pixel and USB connection, then rerun read-only verification after a
timeout. A timeout during a separately approved deletion remains an unknown
journal outcome; it never triggers an automatic retry. Python callers can
supply finite positive `discovery_timeout`, `command_timeout`, and
`hash_timeout` seconds to `Adb` when different limits are needed.

### Enable permanent deletion

New setup and unspecified deletion policy default to `delete_mode = "disabled"`.
Guided cleanup explains a blocking policy and prints the effective local config
location and selected profile. It never enables policy itself.

To opt in intentionally on each Mac:

1. Run verification and a dry-run, and inspect the scope and detailed plan.
2. Understand that this ADB workflow has no supported recoverable trash and
   permanent deletion cannot be undone by HomeOps.
3. Open the effective local TOML config printed by cleanup. In the **existing**
   selected profile table, normally `[backups.pixel]`, add or change
   `delete_mode = "permanent"`. Preserve destination, roots, recursion, and
   other settings; keep `[defaults]` `dry_run = true`. Do not paste another
   profile table or rerun setup to overwrite the current config.
4. Run cleanup again for a fresh plan. Enabling policy never approves a run:
   review, explicit execution confirmation, separate permanent acknowledgement,
   and both-copy revalidation remain required when execution is available.
5. To revoke deletion capability, set that profile back to
   `delete_mode = "disabled"`. Another Mac needs its own intentional setup.

The existing `setup --delete-mode permanent` option remains available for
intentional initial setup. Editing the selected local profile is the way to
enable an already configured installation without replacing its other settings.

### Advanced planning and application

```bash
homeops android cleanup plan
homeops android cleanup apply
```

Plan review is separate from deletion. Apply defaults to a dry-run and
revalidates the exact device, authorized Android source path, and source and
destination size/digest immediately before every action. Permanent cleanup is
disabled unless the profile explicitly uses `delete_mode = "permanent"` and
the user supplies the advanced approvals:

```bash
homeops android cleanup apply \
  --permanent \
  --acknowledge-permanent \
  --confirm \
  --execute
```

Use this only after reviewing the plan and dry-run. Apply records a durable
per-file intent before each request, revalidates the reviewed plan and current
configuration, and confirms the exact source is absent before recording success.
Both copies are rehashed after approval; device identity and source metadata
are checked again at the action boundary. A changed file or policy stops further
actions. Mac media remains untouched.

Per-plan result files include the plan ID in their names; dry-run results are
separate from deletion journals. A newly generated plan never overwrites an
unresolved prior deletion journal. The command identifies retained uncertain
journals for troubleshooting. Unknown outcomes or interrupted intents require
reconciliation or a fresh completed verification and plan with new approval;
they are never retried automatically. A confirmed prior deletion is skipped
only after proving absence on the same device. A reappearing path requires fresh
verification and approval. There is no automatic rollback or promise of trash
recovery. Concurrent apply attempts for the same device and state directory
are refused.

Disconnects, changed files,
uncertain deletion outcomes, and incomplete results fail closed; advanced
`--config`, `--output`, `--report`, and `--plan` options remain available for
scripting and troubleshooting.

Reports and plans are local operational data and must not be committed.

The Android compatibility target is `adb devices` and a non-PTY `adb shell -T`
running fixed `sh` programs with `realpath`, `find -print0`, `stat -c`, and
`sha256sum`. Paths travel over stdin as data, never as interpolated shell source.
Inventory uses NUL framing; whitespace and shell metacharacters in names stay
literal. Control-character names, traversal, unsafe aliases/symlinks, malformed
responses, and unavailable commands fail closed with diagnostics. Successful
parent enumeration proves optional-directory absence; a failed existence test
does not. Remote stat identity, size, mode, and fractional modification/change
timestamps (`%y`/`%z` as well as epoch times) bracket SHA-256 reads; unsupported
stat formats fail closed. Local reads check opened file identity and metadata
as well. The protocol follows the primary AOSP [ADB shell contract](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/main/docs/user/adb.1.md),
[Toybox stat implementation](https://android.googlesource.com/platform/external/toybox/+/refs/heads/main/toys/other/stat.c),
[timestamp formatter](https://android.googlesource.com/platform/external/toybox/+/refs/heads/main/lib/lib.c),
and [checksum implementation](https://android.googlesource.com/platform/external/toybox/+/refs/heads/main/toys/lsb/md5sum.c).
Automated tests use synthetic files, mocked ADB, and local shell quoting checks;
they do not prove compatibility with a particular attached Pixel. Run the
read-only `homeops doctor` probe on that device before verification.

## Repository boundaries

`mac-dotfiles` owns workstation bootstrap, Homebrew Bundle, chezmoi, and
machine configuration. HomeOps owns reusable application logic, CLI tools,
device operations, validation, automation, and tests. Future iOS, Linux,
NAS/storage, networking, and homelab capabilities are backlog only and are
not implemented by the initial module.

## Existing VS Code workspace

The current multi-root workspace is an editing convenience, not a deployment
system. It contains the independent roots `homeops` and `../mac-dotfiles`
relative to the workspace file. On another Mac, clone the repositories as
sibling directories, or manually recreate an equivalent workspace with those
relative paths. Do not put credentials, device identifiers, runtime state, or
OpenSpec planning files in the workspace. Additional independently maintained
repositories can be added later without merging these two repositories.

### Future local OpenSpec Git-bundle archival

This capability is backlog-only and is intentionally not implemented in the
initial module. When eventually implemented, it must:

- require explicit user invocation for create, verify, and restore operations;
- snapshot ignored OpenSpec working-tree files into versioned history before
  creating a bundle, because Git bundles contain objects and refs rather than
  arbitrary ignored files;
- include the local `CHARTER.md` alongside the ignored OpenSpec working-tree
  files in that migration snapshot;
- not bundle `.venv`, compiled binaries, caches, or other machine-specific
  environment files; instead preserve the rebuild recipe (`pyproject.toml`,
  the supported Python version, installer/tool versions, and a future
  platform-appropriate lock or hash-pinned dependency export);
- record enough platform metadata to explain how the environment was rebuilt
  on the source Mac, while allowing dependencies to be resolved afresh on a
  compatible destination Mac;
- use an isolated local Git repository with no remote and never create a
  hosted repository, private mirror, or automatically pushed archival branch;
- preserve OpenSpec directory structure and useful change history;
- verify bundle integrity and support safe, repeatable archive and restore
  operations;
- restore onto another Mac only when explicitly requested.

Illustrative future commands are `homeops archive openspec create`,
`homeops archive openspec verify`, and
`homeops archive openspec restore --bundle <path>`. No archive command is
currently exposed by the CLI.

## OpenSpec privacy

OpenSpec planning documents are local-only. Public source may retain only
approved `.gitkeep` placeholders under `openspec/`; CI checks tracked paths to
prevent accidental publication. `CHARTER.md` is likewise local-only and is
reserved for the future explicit bundle workflow.
