# Contributing to SeeSee

SeeSee is early-stage software — contributions are welcome!

## Development Setup

```bash
git clone https://github.com/brandonjp/seesee-email.git
cd seesee-email
python -m venv .venv
source .venv/bin/activate        # bash / zsh
# source .venv/bin/activate.fish  # fish
pip install -e ".[dev]"
```

## Running Tests

```bash
pytest                       # Run all tests
pytest -x                    # Stop on first failure
pytest tests/test_ingest.py  # Run specific test file
pytest -k "test_search"      # Run tests matching pattern
```

## Code Style

- **Linting:** Ruff (`ruff check .`)
- **Formatting:** Ruff formatter (`ruff format .`)
- **Line length:** 100
- **Type hints:** Required on all function signatures
- **Docstrings:** Google format for public functions/classes

```bash
ruff check .          # Lint
ruff format .         # Format
ruff format --check . # Check format without changing
```

## Styles and Scripts

The admin UI ships its own assets: `seesee/static/tailwind.css` is generated, and
`alpine-*.min.js` is a pinned copy. After using a new Tailwind class in a template, run
`scripts/build-css.sh` (needs Node) and commit the result; a test fails if a class is missing.

Pages send a Content-Security-Policy without inline script. Put behaviour in
`seesee/static/app.js` and pass values through `data-*` attributes, never inside `onclick` or
an Alpine expression: logged email is untrusted input.

## Git Workflow

1. Create a feature branch from `main`:
   - `feature/`, `fix/`, `refactor/`, `docs/`, `chore/`, or `phase-X.X/`
2. Use conventional commits: `feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:`
3. Before submitting a PR:
   - `pytest` passes
   - `ruff check .` passes
   - `ruff format --check .` passes
   - Update `CHANGELOG.md` if behavior changed

## Where to Find Work

- **ROADMAP.md** — Development phases and current focus
- **GitHub Issues** — Bug reports and feature requests
- **TODO comments** in source code — Implementation stubs

## Project Structure

See `.claude/commands/dev.md` for the full project structure and development guide.
