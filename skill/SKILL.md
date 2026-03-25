---
name: pdf-alt-text
description: Use when user asks to add alt-text to a PDF, make a PDF accessible, describe images in a PDF, or tag PDF images for screen readers
---

# PDF Alt-Text

Generate and embed accessible alt-text for images in PDF documents using parallel sub-agents to avoid context window overflow.

## Workflow

The helper script lives at `~/.claude/skills/pdf-alt-text/pdf_alt_text.py`. Run it with `uv run` which auto-installs dependencies.

### Step 1: Extract images

```bash
uv run --with PyMuPDF --with Pillow --with pikepdf ~/.claude/skills/pdf-alt-text/pdf_alt_text.py extract <input.pdf> /tmp/pdf-alt-text-work
```

Creates PNG files and a `manifest.json` in the output directory.

### Step 2: Triage images

Read the manifest and group images by dimensions to identify:
- **Decorative** images (repeated logos, icons) — tag with a simple label like "Company logo"
- **Substantive** images (charts, tables, diagrams) — these need full descriptions

Use a quick Python one-liner to count images by (width, height) to spot repeated decorative elements.

### Step 3: Dispatch sub-agents for descriptions

Split substantive images into batches of 10-15 and dispatch parallel background Agent calls. Each agent gets:

1. The list of image file paths to read
2. Page context from the manifest's `page_texts`
3. These description rules:
   - Tables/spreadsheets: reproduce data as a markdown table
   - Charts/graphs: describe type, axes, data series, key values, trends
   - Screenshots: describe the application and state shown
   - Diagrams: describe structure, flow, and key text
   - Include all visible text, numbers, labels, legends
   - Do NOT start with "Image of" or "This image shows"
   - Bracket anything unclear: [unlabeled axis], [values truncated], etc.
4. Instructions to output a JSON array: `[{"image_id": "...", "alt_text": "...", "summary": "..."}, ...]`
   - `summary` must be under 200 chars for screen readers

Example agent prompt:
```
You are generating alt-text for images from a financial PDF. For each image below,
read the PNG file with the Read tool, then write alt_text and summary (under 200 chars).
Output as JSON array: [{"image_id": "...", "alt_text": "...", "summary": "..."}, ...]

Images:
- /tmp/pdf-alt-text-work/img_4.png (page 3 - Executive Summary)
- /tmp/pdf-alt-text-work/img_8.png (page 7 - Equity table)
...
```

### Step 4: Compile results and update manifest

Once all agents complete, write a Python script that:
1. Collects all agent JSON results into a single list
2. Sets decorative images to their simple label
3. Updates every image's `alt_text` and `summary` in `manifest.json`
4. Saves the updated manifest

Run the script, then present a summary to the user (counts by category). Ask if they want to review specific images or proceed.

### Step 5: Embed and save

```bash
uv run --with PyMuPDF --with Pillow --with pikepdf ~/.claude/skills/pdf-alt-text/pdf_alt_text.py embed <input.pdf> /tmp/pdf-alt-text-work/manifest.json <output.pdf>
```

Save next to input as `<name>-accessible.pdf` unless the user specifies a different path.

## Notes

- Images smaller than 50x50 pixels are skipped automatically during extraction
- The embed step modifies the PDF structure tree (/StructTreeRoot) with /Alt and /ActualText on /Figure elements
- If structure tree modification fails, falls back to XMP metadata embedding
- Sub-agents keep image bytes out of the main context window — critical for PDFs with many images
