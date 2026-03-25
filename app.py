"""Flask application for PDF alt-text tool."""

import hashlib
import io
import os
import uuid
import logging

from flask import Flask, request, jsonify, send_file, render_template
from dotenv import load_dotenv

from utils.pdf_extractor import extract_pdf, ExtractionResult
from utils.alt_text_generator import generate_alt_text
from utils.pdf_modifier import embed_alt_text

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50MB max upload

# In-memory session storage (single-process server)
sessions = {}  # type: dict


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/api/upload", methods=["POST"])
def upload_pdf():
    """Upload PDF, extract images, return metadata."""
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "File must be a PDF"}), 400

    pdf_bytes = file.read()
    if len(pdf_bytes) > 50 * 1024 * 1024:
        return jsonify({"error": "File too large (max 50MB)"}), 400

    try:
        result = extract_pdf(pdf_bytes)
    except Exception as e:
        logger.error(f"PDF extraction failed: {e}")
        return jsonify({"error": f"Failed to extract PDF: {str(e)}"}), 400

    # Create session
    session_id = str(uuid.uuid4())

    # Build full document text with page markers
    full_text = ""
    for page_num in sorted(result.page_texts.keys()):
        full_text += f"--- Page {page_num} ---\n{result.page_texts[page_num]}\n\n"

    # Store session data
    sessions[session_id] = {
        "pdf_bytes": result.pdf_bytes,
        "images": {},
        "page_texts": result.page_texts,
        "full_document_text": full_text,
        "total_pages": result.total_pages,
        "alt_texts": {},  # image_id -> {alt_text, summary, ...}
        "chat_histories": {},  # image_id -> [user_notes]
        "statuses": {},  # image_id -> "pending"|"accepted"|"skipped"
    }

    images_metadata = []
    for img in result.images:
        sessions[session_id]["images"][img.image_id] = {
            "image_bytes": img.image_bytes,
            "page_number": img.page_number,
            "xref": img.xref,
            "bbox": img.bbox,
            "width": img.width,
            "height": img.height,
            "content_hash": img.content_hash,
            "image_name": img.image_name,
            "group_id": img.group_id,
            "group_count": img.group_count,
        }
        sessions[session_id]["statuses"][img.image_id] = "pending"

        images_metadata.append({
            "image_id": img.image_id,
            "page_number": img.page_number,
            "width": img.width,
            "height": img.height,
            "content_hash": img.content_hash,
            "group_id": img.group_id,
            "group_count": img.group_count,
        })

    document_hash = hashlib.sha256(full_text.encode()).hexdigest()

    return jsonify({
        "session_id": session_id,
        "total_pages": result.total_pages,
        "total_images": len(result.images),
        "document_hash": document_hash,
        "images": images_metadata,
    })


@app.route("/api/image/<session_id>/<image_id>")
def get_image(session_id, image_id):
    """Serve an extracted image as PNG."""
    session = sessions.get(session_id)
    if not session:
        return jsonify({"error": "Session not found"}), 404

    image_data = session["images"].get(image_id)
    if not image_data:
        return jsonify({"error": "Image not found"}), 404

    return send_file(
        io.BytesIO(image_data["image_bytes"]),
        mimetype="image/png",
        download_name=f"{image_id}.png",
    )


@app.route("/api/generate-alt-text", methods=["POST"])
def generate_alt_text_route():
    """Generate or regenerate alt-text for one image."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No JSON body"}), 400

    session_id = data.get("session_id")
    image_id = data.get("image_id")
    user_note = data.get("user_note")  # Optional refinement note
    api_key = data.get("api_key")  # Optional user-provided key

    session = sessions.get(session_id)
    if not session:
        return jsonify({"error": "Session not found"}), 404

    image_data = session["images"].get(image_id)
    if not image_data:
        return jsonify({"error": "Image not found"}), 404

    # Add user note to chat history
    if user_note:
        if image_id not in session["chat_histories"]:
            session["chat_histories"][image_id] = []
        session["chat_histories"][image_id].append(user_note)

    # Gather adjacent images (same page + ±1 page)
    target_page = image_data["page_number"]
    adjacent_images = []
    for other_id, other_data in session["images"].items():
        if other_id == image_id:
            continue
        other_page = other_data["page_number"]
        if abs(other_page - target_page) <= 1:
            adjacent_images.append({
                "bytes": other_data["image_bytes"],
                "page": other_page,
                "label": f"Page {other_page}, {other_id}",
            })

    # Gather previously accepted alt-texts
    accepted = {}
    for aid, alt_info in session["alt_texts"].items():
        if session["statuses"].get(aid) == "accepted":
            accepted[f"Page {session['images'][aid]['page_number']}, {aid}"] = alt_info.get("alt_text", "")

    # In production, require user-provided key; in dev, fall back to .env
    effective_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not effective_key:
        return jsonify({"error": "Anthropic API key is required. Please enter your key on the upload page."}), 400

    try:
        result = generate_alt_text(
            image_bytes=image_data["image_bytes"],
            page_number=target_page,
            image_index=image_id,
            full_document_text=session["full_document_text"],
            adjacent_images=adjacent_images,
            accepted_alt_texts=accepted if accepted else None,
            user_notes=session["chat_histories"].get(image_id),
            api_key=effective_key,
        )
    except Exception as e:
        logger.error(f"Alt-text generation failed: {e}")
        return jsonify({"error": f"AI generation failed: {str(e)}"}), 500

    # Store the result
    session["alt_texts"][image_id] = result

    return jsonify({
        "image_id": image_id,
        **result,
        "chat_history": session["chat_histories"].get(image_id, []),
    })


@app.route("/api/save-alt-text", methods=["POST"])
def save_alt_text():
    """Save user's chosen alt-text for an image."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No JSON body"}), 400

    session_id = data.get("session_id")
    image_id = data.get("image_id")
    alt_text = data.get("alt_text")
    summary = data.get("summary")
    status = data.get("status", "accepted")  # "accepted" or "skipped"
    table_data = data.get("table_data")

    session = sessions.get(session_id)
    if not session:
        return jsonify({"error": "Session not found"}), 404

    if image_id not in session["images"]:
        return jsonify({"error": "Image not found"}), 404

    session["alt_texts"][image_id] = {
        "alt_text": alt_text or "",
        "summary": summary or (alt_text[:200] if alt_text else ""),
        "table_data": table_data,
    }
    session["statuses"][image_id] = status

    # Handle bulk skip for duplicate groups
    skipped_ids = [image_id]
    if status == "skipped" and data.get("skip_group"):
        image_data = session["images"][image_id]
        group_id = image_data.get("group_id")
        if group_id:
            for other_id, other_data in session["images"].items():
                if other_id != image_id and other_data.get("group_id") == group_id:
                    session["statuses"][other_id] = "skipped"
                    skipped_ids.append(other_id)

    return jsonify({
        "status": "saved",
        "skipped_ids": skipped_ids,
    })


@app.route("/api/download", methods=["POST"])
def download_pdf():
    """Apply all alt-texts to PDF and return modified file."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No JSON body"}), 400

    session_id = data.get("session_id")

    session = sessions.get(session_id)
    if not session:
        return jsonify({"error": "Session not found"}), 404

    # Build alt-text dict for the modifier
    alt_texts_for_pdf = {}
    for image_id, status in session["statuses"].items():
        if status != "accepted":
            continue

        alt_info = session["alt_texts"].get(image_id, {})
        image_data = session["images"][image_id]

        alt_texts_for_pdf[image_id] = {
            "alt_text": alt_info.get("alt_text", ""),
            "summary": alt_info.get("summary", ""),
            "page_number": image_data["page_number"],
            "xref": image_data["xref"],
            "image_name": image_data["image_name"],
        }

    if not alt_texts_for_pdf:
        return jsonify({"error": "No accepted alt-texts to embed"}), 400

    try:
        modified_pdf = embed_alt_text(session["pdf_bytes"], alt_texts_for_pdf)
    except Exception as e:
        logger.error(f"PDF modification failed: {e}")
        return jsonify({"error": f"PDF modification failed: {str(e)}"}), 500

    return send_file(
        io.BytesIO(modified_pdf),
        mimetype="application/pdf",
        download_name="accessible.pdf",
        as_attachment=True,
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
