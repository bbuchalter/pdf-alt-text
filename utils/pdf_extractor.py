"""PDF image and text extraction using PyMuPDF."""

import hashlib
import io
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import fitz  # PyMuPDF
from PIL import Image


@dataclass
class ExtractedImage:
    image_id: str
    page_number: int  # 1-based
    xref: int
    bbox: Tuple  # (x0, y0, x1, y1)
    width: int
    height: int
    image_bytes: bytes  # PNG bytes
    content_hash: str
    image_name: str  # name in page Resources (e.g. "Im0")
    group_id: Optional[str] = None  # set for duplicate groups
    group_count: int = 1


@dataclass
class ExtractionResult:
    images: List[ExtractedImage] = field(default_factory=list)
    page_texts: Dict[int, str] = field(default_factory=dict)  # page_number -> text
    total_pages: int = 0
    pdf_bytes: bytes = b""


def extract_pdf(pdf_bytes: bytes) -> ExtractionResult:
    """Extract all images and text from a PDF."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    result = ExtractionResult(total_pages=len(doc), pdf_bytes=pdf_bytes)

    # Extract text from all pages
    for page_num in range(len(doc)):
        page = doc[page_num]
        result.page_texts[page_num + 1] = page.get_text("text")

    # Extract images
    seen_xrefs = set()
    image_counter = 0

    for page_num in range(len(doc)):
        page = doc[page_num]
        image_list = page.get_images(full=True)

        for img_info in image_list:
            xref = img_info[0]
            smask = img_info[1]  # soft mask xref

            # Skip duplicates (same xref on multiple pages handled via grouping)
            # But we DO want to track them for duplicate detection
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)

            # Skip soft mask images (they're transparency masks, not content)
            if smask > 0:
                # The image itself is fine; smask is the mask reference
                pass

            try:
                img_data = doc.extract_image(xref)
            except Exception:
                continue

            if not img_data or not img_data.get("image"):
                continue

            raw_bytes = img_data["image"]
            ext = img_data.get("ext", "png")
            width = img_data.get("width", 0)
            height = img_data.get("height", 0)
            colorspace = img_data.get("colorspace", 0)

            # Filter tiny images (likely decorative icons)
            if width < 50 or height < 50:
                continue

            # Convert to PNG via Pillow (handles CMYK and unusual colorspaces)
            try:
                pil_img = Image.open(io.BytesIO(raw_bytes))
                if pil_img.mode in ("CMYK", "RGBA", "LA", "P"):
                    pil_img = pil_img.convert("RGB")
                png_buf = io.BytesIO()
                pil_img.save(png_buf, format="PNG")
                png_bytes = png_buf.getvalue()
            except Exception:
                # If Pillow can't handle it, try using raw bytes
                if ext == "png":
                    png_bytes = raw_bytes
                else:
                    continue

            # Get bounding box
            bbox = _get_image_bbox(page, xref, img_info)

            # Get image name from page resources
            image_name = img_info[7] if len(img_info) > 7 else f"Im{image_counter}"

            content_hash = hashlib.md5(png_bytes).hexdigest()

            image_counter += 1
            result.images.append(ExtractedImage(
                image_id=f"img_{image_counter}",
                page_number=page_num + 1,
                xref=xref,
                bbox=bbox,
                width=width,
                height=height,
                image_bytes=png_bytes,
                content_hash=content_hash,
                image_name=image_name,
            ))

    # Also find images that appear on multiple pages (same xref)
    _find_multi_page_images(doc, result)

    # Group duplicates by content hash
    _group_duplicates(result)

    doc.close()
    return result


def _get_image_bbox(page, xref, img_info):
    """Get the bounding box of an image on a page."""
    try:
        rects = page.get_image_rects(xref)
        if rects:
            r = rects[0]
            return (r.x0, r.y0, r.x1, r.y1)
    except Exception:
        pass

    # Fallback: use image info
    try:
        info_list = page.get_image_info(xrefs=True)
        for info in info_list:
            if info.get("xref") == xref:
                bbox = info.get("bbox")
                if bbox:
                    return tuple(bbox)
    except Exception:
        pass

    return (0, 0, 0, 0)


def _find_multi_page_images(doc, result: ExtractionResult):
    """Track which pages each image xref appears on (for duplicate grouping)."""
    xref_pages = {}
    for page_num in range(len(doc)):
        page = doc[page_num]
        for img_info in page.get_images(full=True):
            xref = img_info[0]
            if xref not in xref_pages:
                xref_pages[xref] = []
            xref_pages[xref].append(page_num + 1)

    # Store page count for images that appear multiple times
    for img in result.images:
        pages = xref_pages.get(img.xref, [])
        if len(pages) > 1:
            img.group_count = len(pages)


def _group_duplicates(result: ExtractionResult):
    """Group images with identical content hashes."""
    hash_groups = {}
    for img in result.images:
        if img.content_hash not in hash_groups:
            hash_groups[img.content_hash] = []
        hash_groups[img.content_hash].append(img)

    for content_hash, group in hash_groups.items():
        if len(group) > 1:
            group_id = f"group_{content_hash[:8]}"
            for img in group:
                img.group_id = group_id
                img.group_count = max(img.group_count, len(group))
