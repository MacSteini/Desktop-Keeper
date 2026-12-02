# Contributing

Desktop-Keeper is a small, dependency-free macOS utility. Keep changes focused, preserve the command-line interface unless a change has been agreed, and avoid adding runtime dependencies without prior discussion.

## Useful contributions

- Reproducible bug reports for a specific macOS and display configuration.
- Focused fixes for saving, matching, or restoring desktop layouts.
- Improvements to LaunchAgent setup, diagnostics, logging, or recovery.
- Documentation changes that make installation, permissions, daily use, or troubleshooting clearer.

## Reporting a bug

Include:

- the macOS version and relevant display arrangement
- the exact command that was run
- the expected and observed result
- the output from `./Desktop-Keeper.py status` or `./Desktop-Keeper.py doctor`, when relevant
- the smallest relevant extract from `./Desktop-Keeper.py log`

Desktop item names, local paths, display metadata, and logs may contain private information. Redact them before opening an issue. Never include credentials or other secrets.

## Before changing behaviour

Open an issue before changing a user-facing or persistent contract, including:

- command names, options, output, or exit behaviour
- the saved-layout format or display fingerprinting
- LaunchAgent identifiers, paths, or lifecycle behaviour
- permission requirements
- files removed by `uninstall`

Update `README.md` in the same pull request when a change affects installation, commands, stored files, permissions, limitations, or troubleshooting.

## Release Preparation

Before every release, update `APP_VERSION` in `Desktop-Keeper.py` to the release version without the leading `v`, and verify that the interactive menu shows the product name followed by `v<version>`.

Inspect the ZIP and TAR produced by `git archive` at the release commit. Each should contain exactly `Desktop-Keeper.py`, `README.md` and `LICENCE`. Draft the release notes with the supported Python version, first setup, local storage and optional notifications. Link the guides at the release tag so the instructions match the download. After publication, check both downloads and the asset list for unexpected files.

## Local checks

Use a complete repository checkout for development and these checks. Release archives are intended for end users and do not include `tests/` or this contributor guide.

Use macOS for functional testing. Place the working copy outside protected locations such as Desktop, Documents, Downloads, iCloud Drive, network volumes, and removable drives when testing the background LaunchAgent.

The Python runtime uses only the standard library. The GitHub Actions workflow runs the unit suite on `macos-15-intel` with Python 3.9 and 3.15. Run the lint and format checks below separately.

Run these checks first. The compilation check writes bytecode under `TMPDIR` (or `/tmp` if unset) rather than next to the source:

```sh
python3 -B -m unittest discover -s tests
PYTHONPYCACHEPREFIX="${TMPDIR:-/tmp}/desktop-keeper-pycache" python3 -m py_compile Desktop-Keeper.py
python3 -B Desktop-Keeper.py --help
git diff --check
```

The unit suite exercises the real `osascript` argument parser with fixture-only scripts for crafted filenames, but it does not control Finder or submit notifications. Native transport, installation, rollback, ownership and permission-flow tests use temporary fixtures and mocked process/helper boundaries; they never install or launch the native app. Set `TMPDIR` to a private test directory when isolating all fixtures.

The canonical Swift notification source is embedded in `Desktop-Keeper.py`. Keep it there so a standalone Home copy and release archive need no sibling build resources. Explicit enable/authorize/test builds only with installed Apple Command Line Tools; default-off, plain setup/restart and watcher delivery must not compile or request permission. Native compilation and visible runtime checks are separate from unit coverage. No paid developer account is required for local ad-hoc signing.

If Ruff 0.17.5 and pyflakes are available, also run:

```sh
ruff check Desktop-Keeper.py tests
ruff format --check Desktop-Keeper.py tests
pyflakes Desktop-Keeper.py tests/test_desktop_keeper.py
```

The repository Ruff configuration targets Python 3.9, requires Ruff 0.17.5, and stores its cache under `~/Library/Caches/Desktop-Keeper/ruff`. Its file-specific exceptions retain existing annotations and explicit test context nesting; review them when changing those areas or upgrading Ruff.

Use `./Desktop-Keeper.py restore --dry-run` before a live restore. Commands such as `setup`, `save`, `start`, `stop`, `restart`, `log --clear`, and `uninstall` change local state; run them only when the test requires that behaviour.

## Pull requests

Keep each pull request focused on one change. Include:

- what changed and why
- which checks passed
- the macOS and display configuration used for functional testing
- any user-visible behaviour that was not tested

Native-helper changes also need evidence for permission-free status, visible delivery, harmless clicks, preference retention across updates and rollback. Test uninstall ownership through isolated fixtures; do not run a live profile-deleting uninstall as an incidental notification check.

Do not commit saved layouts, logs, generated LaunchAgent files, local diagnostic output, or machine-specific paths.
