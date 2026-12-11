# Installation and local renderer setup

V0.2.0 renderer source-only distribution; the optional GUI includes ComposerLint’s own compiled launcher. Tested platform evidence is macOS Apple Silicon with
CPython 3.12. Other platforms remain unverified. Do not infer Windows compatibility
from the existence of upstream wheels: filesystem, process and approval adapters
still need work. Intel dependencies remain under investigation without a downgrade.

## Graphical installation (macOS Apple Silicon)

Recommended for ordinary users when the ZIP is available on the official
[GitHub Releases page](https://github.com/kyc-212/ComposerLint/releases):

1. Download `ComposerLint-Setup-macOS-arm64.zip` and its `.zip.sha256` file from the
   same release. The SHA-256 identifies the exact download; it does not prove safety
   or substitute for an Apple-verified developer identity. Optional Terminal check:
   `shasum -a 256 -c ComposerLint-Setup-macOS-arm64.zip.sha256` in the download folder.
2. Double-click the ZIP to extract **ComposerLint Setup.app**. Open that app.
3. This app is **not Developer ID signed or notarized**. If macOS blocks it because
   Apple cannot verify it, close the warning. Only if you trust this exact release,
   open **System Settings → Privacy & Security**, find the message naming
   **ComposerLint Setup**, and choose **Open Anyway**. Review the confirmation and
   choose **Open**; macOS may require your authentication. Apple makes this option
   available for a limited time after the blocked launch. If it is absent, retry
   opening the app once. See [Apple's current instructions](https://support.apple.com/en-us/102445).
   Do not override a warning that says the app is malicious or damaged; stop and
   report it. Never disable Gatekeeper or remove quarantine. ZIP extraction does
   not avoid security checks. Organization policies may disallow this exception.
4. Choose full setup (viewer/editing) or text analysis only. Review the pinned
   Python/uv download and stable source preparation plan. Approve or cancel.
   The app installs private tools, without replacing system Python or using Homebrew.
5. Review the second plan covering locked packages, the official prebuilt PyPI
   Verovio 6.3.0 wheel (for full setup), and verification checks. Approve to proceed.
   No Apple Command Line Tools or local C++ compilation are required. Watch actual
   progress/logs; Cancel interrupts setup, and Retry rechecks retained work.
6. At completion, no global client settings have been changed yet. Choose a client
   from the picker (**Codex, Claude Desktop, Gemini CLI, Cursor, Kimi Code,
   WorkBuddy**) and click **Connect…** to review the exact target path, timestamped
   backup path, Skill links, and unified diff before clicking **Approve & Apply**
   — or click **Copy MCP JSON** (for DeepSeek-powered and future MCP clients) or
   copy the manual instructions instead. Restart your client after connecting.

Files live under `~/Library/Application Support/ComposerLint/setup/`: private pinned
bootstrap tools, immutable verified source/Skills, and separate recipe environments.
Keep this stable tree in place. After completion, you may move or remove the downloaded
ZIP and setup app; installed operation does not depend on their location. Existing
configurations, scores, workspaces and exports stay untouched. No human MusicXML
export approval is automated. Full setup installs official Verovio 6.3.0 into the
single runtime environment and activates only after smoke and renderer controls pass.

Updates are manual: download a new reviewed release's ZIP and run it. Unchanged
verified materials can be reused; a changed recipe creates a separate environment
and asks for consent again. No silent update or removal of previous installations.
If setup fails, read the visible error/log location, resolve the stated prerequisite,
network or integrity issue, then retry. Hash failures must be investigated, never
ignored. The Terminal/manual fallback below remains available. Do not move virtual
environments or delete shared private configuration as an uninstall shortcut.

The launcher requires macOS 14+ on native Apple Silicon. Only exact environments
listed in the packaging verification evidence are demonstrated; Intel, Windows,
Linux and other macOS versions remain unverified. The ZIP contains no renderer
binaries, fonts, Python/uv binaries or dependency environments. Internet acquisition
still occurs after consent. See [packaging/release notes](../macos/README.md).

## Core environment

### Guided setup (macOS Apple Silicon)

Use a native ARM64 terminal and existing CPython 3.12 and uv. Setup checks them
before changing anything. The demonstrated prerequisite versions are Python 3.12.13
and uv 0.12.3. Other macOS versions still need actual verification.

If prerequisites are missing, install them yourself using the official
[Python](https://www.python.org/downloads/macos/) and
[uv](https://docs.astral.sh/uv/getting-started/installation/) instructions.
No Apple Command Line Tools, Homebrew, Python or uv installer runs silently.
Select an existing interpreter explicitly if needed:

```sh
COMPOSERLINT_SETUP_PYTHON=/absolute/path/to/python3.12 ./install.sh
```

Normally just run `./install.sh`. Choose full setup, text analysis only, or cancel.
Setup displays its destinations, packages, pinned official renderer wheel and
verification checks, then asks for explicit approval. There is no automatic yes option.
EOF/cancellation grants no permission. Do not use `sudo`.

```sh
./install.sh --mode full
./install.sh --mode text
./install.sh --check                  # read-only full-install readiness/integrity check
./install.sh --mode text --check      # read-only text-install check
./install.sh --mode full --offline    # consent still required; no network acquisition
```

Environments, cached official wheel and `setup.log` live under
`.composerlint-setup/<recipe-id>/` in the source tree, excluded from Git and
source packaging. The recipe binds source/test/Skill/setup files, dependency pins,
Python identity and host platform. A changed recipe selects a separate installation;
the previous one stays intact. Keep the source tree and installation at their
original absolute paths. Do not move virtual environments or delete referenced artifacts.

Use `--prefix /absolute/private/path` for an isolated installation; its parent must
exist, with no symlinked ancestors. An existing unrelated destination is refused.
For a custom prefix, choose a location outside Git checkouts to keep artifacts private.
Setup never touches an existing `.venv`, application configuration, scores, temporary
workspaces or exports. The printed absolute MCP command selects this installation
without changing defaults. Keep any intentional configuration/data/export overrides
in your MCP settings.

Full setup installs ComposerLint from unchanged `uv.lock` and the official prebuilt
PyPI Verovio 6.3.0 wheel from `requirements-viewer.txt` into the single `runtime`
environment. Locked pytest/Hatchling are included for validation and the ComposerLint
build; no external Skill validator is installed. The core build backend is provisioned
from the lock before building without isolation. Third-party packages require compatible
wheels; there is no implicit source-build fallback for missing prerequisite binaries.

Setup runs one smoke sequence: authored analysis with unchanged input, real stdio
MCP version/tool discovery, and the authored `xml_tie_order` + official Verovio 6.3.0
controls (deferred/forward/open ties, warning refusal and multipage source
correspondence). It does not run a broad analysis campaign or approve/export a
candidate. Activation (`complete.json`) occurs only after these checks pass.

Rerun the same command after a failure. Verified downloads are reused. Changed hashes
refuse, rather than silently generating replacement pins. An interrupted activation
or damaged managed environment may require a fresh `--prefix`; existing evidence
is preserved. A retry checks dependencies without removing the separately installed
official Verovio. `--check` reads completion records and package versions;
it does not rerun behavioral tests, install packages or access the network.

Strict offline setup requires the managed `uv-cache/` to contain all locked core
wheels and metadata, plus the official ARM64 wheel at
`<prefix>/official/verovio-6.3.0-cp310-abi3-macosx_13_0_arm64.whl`.
Missing material fails with no online fallback.
Offline is not a promise that a fresh clone contains dependencies. On failure inspect
`<prefix>/setup.log`, resolve the reported prerequisite/cache/integrity issue, then
retry or follow the manual route below. Previously selected working installations
remain available.

### Manual fallback

Start from the complete source file set and existing Python 3.12/uv executables.
Use your own absolute paths; keep the installation and cache separate from scores.

```sh
cd /absolute/path/to/ComposerLint
uv sync --locked --no-editable --python /absolute/path/to/python3.12 --no-python-downloads
.venv/bin/python -B examples/normalize.py tests/fixtures/basic.musicxml
.venv/bin/python -B examples/analyze.py tests/fixtures/basic.musicxml
```

`uv sync` installs locked dependencies and the local project. It may download
packages; obtain any required permission first. `--no-dev` omits development tools.
For a prepopulated cache, `uv sync --offline --locked ...` refuses missing artifacts
instead of downloading. No software is installed automatically by an MCP request.
Do not replace locked versions or use an old V0.1 wheel.

The package declares Python >=3.11, but the release baseline is CPython 3.12.
The optional external Skill validator requires PyYAML; it is not a runtime dependency
and is not installed by this project. Built-in Skill/discovery checks can be run
without that external validator. Source fixtures/examples require the source tree;
the Python wheel alone does not contain the Skills or complete tests.

## MCP and Skills

### Optional one-command client connection (consent-first)

Setup never edits global AI client settings automatically. After installation, you
can run `tools/connect_client.py` (or choose your client and click **Connect…** in
**ComposerLint Setup.app**). It shows the exact target file, timestamped backup path,
and unified diff, and writes atomically only after explicit approval (use `--dry-run`
to preview without prompting):

```sh
# Supported --client values: codex, claude-desktop, gemini-cli, cursor, kimi-code, workbuddy
/absolute/path/to/runtime/bin/python -I -B tools/connect_client.py \
  --client codex --python /absolute/path/to/runtime/bin/python --source /absolute/path/to/ComposerLint
```

- **Default config paths:**
  - `codex`: `~/.codex/config.toml` (honors `$CODEX_HOME`) + Skills in `~/.agents/skills/` (pass `--skills-dir ~/.codex/skills` for older Codex installs).
  - `claude-desktop`: `~/Library/Application Support/Claude/claude_desktop_config.json` (attach `skills/composer-{import,review,edit}/SKILL.md` to a Claude Project if desired).
  - `gemini-cli`: `~/.gemini/settings.json` (`mcpServers` merged, all other settings preserved).
  - `cursor`: `~/.cursor/mcp.json`.
  - `kimi-code`: `~/.kimi-code/mcp.json` (honors `$KIMI_CODE_HOME`).
  - `workbuddy`: `~/.codebuddy/.mcp.json` + Skills in `~/.codebuddy/skills/` (honors `$CODEBUDDY_CONFIG_DIR`; if your WorkBuddy desktop install uses `~/.workbuddy/`, pass `--config-path ~/.workbuddy/mcp.json --skills-dir ~/.workbuddy/skills`).
- **DeepSeek-powered and other MCP clients:** Click **Copy MCP JSON** in **ComposerLint Setup.app** (or use the manual `Command` / `Arguments` below) to paste the standard `mcpServers` block into any compatible MCP client.
- **Non-destructive guarantee:** Existing MCP servers, comments, and unrelated settings
  are preserved; malformed JSON/TOML or unsupported inline TOML tables refuse cleanly
  with manual fallback instructions. Existing non-symlink Skill directories are never overwritten.

### Manual fallback

Configure your client to launch this interpreter and argument list as a local
stdio MCP server, with a server-visible source path:

```text
Command: /absolute/path/printed/by/installer/runtime/bin/python
Arguments: -B -m composerlint.server
```

Keep diagnostic output on stderr. The `composerlint-mcp` console entry point is
also available. For manual setup substitute your `.venv/bin/python`.
No AI client settings are changed without your approval.
Supported MCP clients include Codex, Claude Desktop, Gemini CLI, Cursor, Kimi Code,
WorkBuddy, and any standard stdio MCP client with local filesystem access (Codex is
the primary verified interactive client). Inspect the negotiated server version
and actual tools after connecting. V0.2.0 currently exposes 18 tools, including
import, review, analysis/evaluation, viewer/selection and temporary editing tools.

Keep `skills/composer-import`, `skills/composer-review` and `skills/composer-edit`
and their relative `.agents/skills/` links. Open the extracted project in a fresh
Skill-capable session and verify discovery. The separate Python-generated sdist omits discovery links to preserve the real
Skill folders; recreate them when using that form. If an archive extractor does not retain
links, recreate each project-local relative link to `../../skills/<skill-name>`
using the installed OS tools, or use the client's supported manual Skill-loading
mechanism. Do not assume Windows symlink behavior has been verified. No global
Skill installation is required for the demonstrated project-local route.

For a missing link only, from the source root use (substitute each of the three
Skill names): `ln -s ../../skills/composer-review .agents/skills/composer-review`.
Create `.agents/skills` first if the sdist omitted that directory. Do not overwrite
an existing link/folder. Restart a Skill-capable session and verify actual discovery.

## Optional notation renderer (official PyPI Verovio 6.3.0)

No renderer binary, font software or upstream source tree is included in ComposerLint.
For the full viewer and editing workflow, install the official prebuilt PyPI
`verovio==6.3.0` wheel into the main ComposerLint environment using the hash-pinned
`requirements-viewer.txt` (macOS ARM64 CPython 3.10+ stable ABI wheel):

```sh
uv pip install --python .venv/bin/python --require-hashes --only-binary :all: -r requirements-viewer.txt
```

ComposerLint runs `verovio_worker.py` in an isolated subprocess (`-I -B`, 15-second
timeout, bounded output, zero-warning refusal) and applies its render-only
`xml_tie_order` pre-pass to handle deferred intra-measure cross-voice ties without
modifying original score bytes or compiling C++ locally. After installing official
`verovio==6.3.0`, verify behavior with:

```sh
.venv/bin/python -B -m pytest -q tests/test_xml_tie_order.py tests/test_renderer_packaging_equivalence.py
```

Legacy `renderer.json` files or `COMPOSERLINT_RENDERER_CONFIG` settings from earlier
patched-renderer setups are safely ignored and are no longer required. Intel Mac,
Windows and Linux installations remain unverified and require their own platform
wheel hashes and runtime verification.

## Formats, paths and troubleshooting

- Uncompressed partwise `.musicxml`/`.xml` uses existing admission. MIDI is analysis-only.
- `.mxl` uses the declared container primary root without archive extraction.
- `.mscz` requires separately installed MuseScore Studio 4. Configure an absolute
  `COMPOSERLINT_MUSESCORE` executable path if discovery fails. No converter is bundled.
- Normal conversion requires exit zero and admitted MusicXML. A narrowly verified
  macOS Studio 4.7.3 shutdown-abort recovery compares complete supported native/MusicXML
  facts and binds immutable diagnostics. It is not general acceptance of failed output.
  Unsupported structures, ambiguous logs or mismatches refuse. A different Studio
  release may behave differently and is not automatically verified.
- Recovery supports a conservative single-staff/single-voice native envelope; tuplets,
  multivoice/staff parts and ambiguous/cross-measure ties can refuse. Import success
  does not establish complete engraving/playback fidelity or editing eligibility.
- Core exact/creative editing has conservative structure, tie, lane and timing guards.
  Retain all independent verification; see the authoritative `composer-edit` Skill
  for supported operation families and bounds.
- Use absolute paths on the server host. Relative paths resolve against server cwd.
  Uploading an attachment does not itself make a local path available to the server.
- On macOS configuration/data default to `~/Library/Application Support/ComposerLint`.
  New exports go to `exports/`; only known application/final directories are created,
  and their parent must exist. Explicit export parents must already exist.
- Server-owner overrides: `COMPOSERLINT_CONFIG_DIR`, `COMPOSERLINT_DATA_DIR`,
  `COMPOSERLINT_EXPORT_DIR`, `COMPOSERLINT_TEMP_DIR`. All must be absolute. The temporary
  override must be an existing non-symlink directory; workspaces remain private/unique.
- Missing renderer: use text review or install official `verovio==6.3.0` via
  `requirements-viewer.txt` / `./install.sh --mode full`. Any legacy `renderer.json`
  or `COMPOSERLINT_RENDERER_CONFIG` is safely ignored.
- Viewer unavailable: check client local-browser/loopback permissions. Keep Host,
  Origin, capability and nonce checks; do not expose the local listener externally.
- Stale or expired source/proposal: refresh existing evidence or reimport as appropriate;
  obtain a new candidate and human approval. Temporary work is not a saved export.

For eligible M6 export, personally inspect and approve the exact proposal in the
viewer/native macOS dialog. Reject/timeout/unavailable confirmation saves no successful
export. M5-only pitch previews remain temporary. The AI must not operate approval
or copy temporary XML as a substitute. Existing independent staged-byte verification,
exclusive file creation and receipt validation remain mandatory.

