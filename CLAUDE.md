# PDF Alt-Text Tool

## Important Rules for Autonomous Operation

**NEVER use multi-line bash commands, backgrounding (&), or complex chaining (;, &&) in Bash tool calls.** These cause permission prompts that block unattended runs.

Instead:
- Use `python3 -c "..."` with single-line scripts for quick tests
- Put multi-step test scripts in a `.py` file and run that file
- Use the `run_in_background` parameter on the Bash tool instead of `&`
- Keep each Bash call to a single, simple command
- Port 5000 is used by AirPlay on macOS. Use port 8080 for local dev.

## Project Structure

- `app.py` — Flask app with all API routes
- `utils/pdf_extractor.py` — PyMuPDF image/text extraction
- `utils/alt_text_generator.py` — Claude Vision API integration
- `utils/pdf_modifier.py` — pikepdf structure tree modification
- `templates/index.html` — SPA shell with Tailwind CDN
- `static/js/app.js` — SPA logic (upload, review wizard, download)
- `static/css/style.css` — Supplemental styles
- `test_e2e.py` — Playwright end-to-end test

## Tech Stack

- Python 3.9 (system Python on macOS) — do NOT use 3.10+ type hints (no `str | None`, use `Optional[str]`)
- Flask, PyMuPDF (fitz), pikepdf, anthropic SDK, Pillow
- Claude model: `claude-opus-4-6`
- Deployment: Fly.io (Dockerfile, fly.toml)

## Environment

Required in `.env`:
- `ANTHROPIC_API_KEY` — Anthropic API key (also read automatically by the SDK)
- `FLY_API_TOKEN` — Fly.io deploy token

## Commands

Dev server: `PORT=8080 python3 app.py`

E2E test (requires server running on 8080): `python3 test_e2e.py`

Deploy: `flyctl deploy --remote-only -a pdf-alt-text`

## Testing

Run extraction test: `python3 -c "from utils.pdf_extractor import extract_pdf; ..."`
Run Flask test client tests via single python3 -c commands, not by starting a server.
E2E tests use Playwright (`pip3 install playwright` + `python3 -m playwright install chromium`).
