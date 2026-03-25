"""Claude Vision API integration for context-aware alt-text generation."""

import base64
import json
import time
from typing import Dict, List, Optional

import anthropic

SYSTEM_PROMPT = """You are an expert at describing images for accessibility and AI readability.
You specialize in financial documents containing spreadsheets, charts, graphs,
and application screenshots.

Rules:
- If the image contains a table or spreadsheet: reproduce the data as a
  markdown table. Include all visible rows and columns with headers.
- If the image contains a chart or graph: describe the chart type, axes,
  data series, key values, and trends.
- If the image contains a UI screenshot: describe what application/screen
  is shown and what state it displays.
- Include any visible text, numbers, labels, and legends.
- Use the surrounding document text for context about what the image represents.
- Do not start with "Image of" or "This image shows".
- CRITICAL: If information is missing, ambiguous, or unreadable in the image,
  you MUST flag it explicitly. In your alt-text, bracket missing info like:
  [unlabeled axis], [column header not visible], [values truncated],
  [legend missing], [units not specified], [data partially obscured].

You MUST respond with valid JSON in this exact format:
{
  "alt_text": "your alt-text here",
  "summary": "a 1-2 sentence summary suitable for screen readers (under 200 chars)",
  "detected_type": "table|chart|screenshot|diagram|infographic|general",
  "warnings": [
    {"severity": "high|medium|low", "message": "description of issue"}
  ],
  "confidence": 0.85,
  "table_data": null
}

For tables, populate table_data as an array (one entry per table in order of appearance):
{
  "table_data": [{"headers": ["Col1", "Col2"], "rows": [["val1", "val2"]]}]
}

The "summary" field should be a concise version of alt_text (under 200 chars) for screen readers.
The "alt_text" field should be the complete, detailed description (can be long for complex tables/charts).
"""


def generate_alt_text(
    image_bytes: bytes,
    page_number: int,
    image_index: int,
    full_document_text: str,
    adjacent_images: Optional[List[Dict]] = None,
    accepted_alt_texts: Optional[Dict] = None,
    user_notes: Optional[List[str]] = None,
    api_key: Optional[str] = None,
) -> Dict:
    """Generate alt-text for a single image using Claude Vision.

    Args:
        image_bytes: PNG bytes of the target image
        page_number: 1-based page number
        image_index: Index of image on this page
        full_document_text: All page text concatenated with page markers
        adjacent_images: List of dicts with 'bytes', 'page', 'label' for context images
        accepted_alt_texts: Dict of previously accepted alt-texts {image_id: alt_text}
        user_notes: List of user refinement notes from prior rounds
        api_key: Optional user-provided Anthropic API key

    Returns:
        Dict with alt_text, summary, detected_type, warnings, confidence, table_data
    """
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()

    # Build the message content
    content = []

    # Target image
    b64_image = base64.standard_b64encode(image_bytes).decode("utf-8")
    content.append({
        "type": "text",
        "text": f"[TARGET IMAGE — Page {page_number}, Image {image_index}]"
    })
    content.append({
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": b64_image,
        }
    })

    # Adjacent images for context (same page and ±1 page)
    if adjacent_images:
        for adj in adjacent_images:
            adj_b64 = base64.standard_b64encode(adj["bytes"]).decode("utf-8")
            content.append({
                "type": "text",
                "text": f"[Context image — {adj['label']}]"
            })
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": adj_b64,
                }
            })

    # Full document text
    content.append({
        "type": "text",
        "text": f"FULL DOCUMENT TEXT (all pages):\n{full_document_text}"
    })

    # Previously accepted alt-texts
    if accepted_alt_texts:
        accepted_section = "PREVIOUSLY ACCEPTED ALT-TEXT:\n"
        for img_id, alt in accepted_alt_texts.items():
            accepted_section += f"- {img_id}: {alt[:200]}...\n" if len(alt) > 200 else f"- {img_id}: {alt}\n"
        content.append({"type": "text", "text": accepted_section})

    # Target identification and instructions
    instruction = f"TARGET: Page {page_number}, Image {image_index} (the first image above)\n\n"

    if user_notes:
        instruction += "User's refinement notes from prior rounds:\n"
        for i, note in enumerate(user_notes, 1):
            instruction += f"  {i}. {note}\n"
        instruction += "\nIncorporate the user's feedback to improve the alt-text.\n\n"

    instruction += "Generate alt-text for the TARGET IMAGE. Respond with valid JSON only."
    content.append({"type": "text", "text": instruction})

    # Call Claude with retries
    response = _call_claude_with_retries(client, content)
    return _parse_response(response)


def _call_claude_with_retries(client, content, max_retries=3):
    """Call Claude API with exponential backoff on rate limits."""
    for attempt in range(max_retries):
        try:
            response = client.messages.create(
                model="claude-opus-4-6",
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": content}],
            )
            return response
        except anthropic.RateLimitError:
            if attempt < max_retries - 1:
                wait = (2 ** attempt) * 5  # 5s, 10s, 20s
                time.sleep(wait)
            else:
                raise
        except anthropic.APIError as e:
            if attempt < max_retries - 1 and e.status_code >= 500:
                time.sleep(2 ** attempt)
            else:
                raise


def _parse_response(response) -> dict:
    """Parse Claude's JSON response into structured alt-text data."""
    text = response.content[0].text.strip()

    # Try to extract JSON from the response (handle markdown code blocks)
    if text.startswith("```"):
        # Remove markdown code block markers
        lines = text.split("\n")
        text = "\n".join(lines[1:-1]) if lines[-1].strip() == "```" else "\n".join(lines[1:])
        text = text.strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # If JSON parsing fails, treat the whole response as alt-text
        return {
            "alt_text": text,
            "summary": text[:200],
            "detected_type": "general",
            "warnings": [{"severity": "low", "message": "AI response was not structured JSON; using raw text"}],
            "confidence": 0.5,
            "table_data": None,
        }

    # Normalize table_data: wrap single-object responses in an array for backwards compat
    table_data = data.get("table_data")
    if isinstance(table_data, dict):
        table_data = [table_data]

    return {
        "alt_text": data.get("alt_text", text),
        "summary": data.get("summary", data.get("alt_text", text)[:200]),
        "detected_type": data.get("detected_type", "general"),
        "warnings": data.get("warnings", []),
        "confidence": data.get("confidence", 0.7),
        "table_data": table_data,
    }
