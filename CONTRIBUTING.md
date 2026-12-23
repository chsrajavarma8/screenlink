# Contributing to ScreenLink

Thanks for helping! Bug reports, docs fixes and code are all welcome.

## Ground rules

- **Security problems:** report privately (see [SECURITY.md](SECURITY.md)), never in a public issue.
- **Keep the concept.** ScreenLink is a self-hosted remote desktop with no accounts and no cloud. Please open an issue to discuss before starting anything that changes that.
- **Consent is non-negotiable.** Features must never let someone connect, control or record without the host seeing it.
- Be kind; see the [Code of Conduct](CODE_OF_CONDUCT.md).

## Development setup

```bash
git clone https://github.com/chsrajavarma8/screenlink.git
cd screenlink
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
pip install -e .
```

Run it against a **synthetic screen**, so nothing real is shared or clicked while you develop:

```bash
python -m screenlink serve --capture-backend synthetic
```

Open the printed `http://127.0.0.1:8765/#token=...` link.

## Checks (CI runs the same)

```bash
ruff check screenlink tests      # lint + security rules
mypy                             # types
pytest -q                        # 147 tests; the browser test runs only if Chrome/Chromium is installed
pip-audit -r requirements.txt    # known vulnerabilities
python -m build                  # wheel + sdist
node --check screenlink/client/web/app.js   # JS syntax (optional locally)
```

## Building the Windows app

`ScreenLink.exe` is built with PyInstaller from `packaging/`. On Windows:

```bash
pip install -r requirements.txt pyinstaller "opencv-python-headless>=4.8" "dxcam>=0.0.5"
python packaging/build_exe.py      # writes dist/ScreenLink.exe and prints its SHA-256
python packaging/build_exe.py --installer   # also dist/ScreenLink-Setup.exe (needs Inno Setup 6)
```

The installer is defined in `packaging/ScreenLink.iss`. Pushing a `v*` tag builds both in CI and attaches them to the GitHub release together with the wheel, sdist and `SHA256SUMS.txt`.

## Project layout

See [ARCHITECTURE.md](ARCHITECTURE.md). In short:
- `capture/` produces frames;
- `transport/` moves them and authenticates;
- `control/` applies input and commands;
- `host.py` ties them together;
- `client/web/` is the browser UI. It has no build step and no framework: plain HTML, CSS and JS served as static files.

## Coding guidelines

- **Python:** type hints, `ruff`-clean, no blocking work on the event loop (use the right executor), no `print` in library code (use `logging`).
- **Every new WebSocket command** needs a schema entry in `control/commands.py`. Decide explicitly whether viewers may use it (`VIEWER_COMMANDS`) and whether it's a desktop-changing command (`CONTROL_COMMANDS`).
- **Paths from users** go through `files.safe_join` or a strict id regex. Never build a path from raw input.
- **Web client:** put dynamic text in the DOM with `textContent` or the `el()` helper, never `innerHTML`; no inline scripts or styles (the CSP blocks them).
- **Tests:** every bug fix gets a regression test. Use `make_synthetic_host` and the `Harness` in `tests/test_server_integration.py` for anything that touches the protocol.

## Pull requests

1. Fork, then branch from `main` (`fix/…`, `feat/…`, `docs/…`).
2. Keep PRs focused, and add an entry under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).
3. Make sure all checks above pass, and fill in the PR template.
4. A maintainer reviews; please respond to comments within a couple of weeks or the PR may be closed (you can always reopen).

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
