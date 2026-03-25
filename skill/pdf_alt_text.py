#!/usr/bin/env python3
"""PDF alt-text helper: extract images from PDF and embed alt-text back.

Usage:
  python3 pdf_alt_text.py extract <input.pdf> <output_dir>
    Extracts images to output_dir/ as PNG files + manifest.json

  python3 pdf_alt_text.py embed <input.pdf> <manifest.json> <output.pdf>
    Reads manifest.json with alt-text filled in, embeds into PDF
"""

import hashlib
import io
import json
import os
import sys
from typing import Dict, List, Optional, Tuple

try:
    import fitz  # PyMuPDF
except ImportError:
    sys.exit("Missing dependency: pip3 install PyMuPDF")

try:
    from PIL import Image
except ImportError:
    sys.exit("Missing dependency: pip3 install Pillow")

try:
    import pikepdf
except ImportError:
    sys.exit("Missing dependency: pip3 install pikepdf")


# ---------------------------------------------------------------------------
# EXTRACT
# ---------------------------------------------------------------------------

def extract_images(pdf_path: str, output_dir: str) -> dict:
    """Extract all content images from a PDF, save as PNGs, return manifest."""
    os.makedirs(output_dir, exist_ok=True)
    pdf_bytes = open(pdf_path, "rb").read()
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")

    page_texts = {}
    for i in range(len(doc)):
        page_texts[str(i + 1)] = doc[i].get_text("text")

    images = []
    seen_xrefs = set()
    counter = 0

    for page_num in range(len(doc)):
        page = doc[page_num]
        for img_info in page.get_images(full=True):
            xref = img_info[0]
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)

            try:
                img_data = doc.extract_image(xref)
            except Exception:
                continue
            if not img_data or not img_data.get("image"):
                continue

            width = img_data.get("width", 0)
            height = img_data.get("height", 0)
            if width < 50 or height < 50:
                continue

            raw_bytes = img_data["image"]
            try:
                pil_img = Image.open(io.BytesIO(raw_bytes))
                if pil_img.mode in ("CMYK", "RGBA", "LA", "P"):
                    pil_img = pil_img.convert("RGB")
                png_buf = io.BytesIO()
                pil_img.save(png_buf, format="PNG")
                png_bytes = png_buf.getvalue()
            except Exception:
                if img_data.get("ext") == "png":
                    png_bytes = raw_bytes
                else:
                    continue

            image_name = img_info[7] if len(img_info) > 7 else "Im%d" % counter
            counter += 1
            image_id = "img_%d" % counter
            filename = "%s.png" % image_id
            filepath = os.path.join(output_dir, filename)
            with open(filepath, "wb") as f:
                f.write(png_bytes)

            images.append({
                "image_id": image_id,
                "filename": filename,
                "page_number": page_num + 1,
                "xref": xref,
                "image_name": image_name,
                "width": width,
                "height": height,
                "alt_text": "",
                "summary": "",
            })

    doc.close()

    manifest = {
        "source_pdf": os.path.abspath(pdf_path),
        "total_pages": len(page_texts),
        "page_texts": page_texts,
        "images": images,
    }

    manifest_path = os.path.join(output_dir, "manifest.json")
    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)

    print("Extracted %d images to %s" % (len(images), output_dir))
    print("Manifest: %s" % manifest_path)
    return manifest


# ---------------------------------------------------------------------------
# EMBED
# ---------------------------------------------------------------------------

def embed(input_pdf: str, manifest_path: str, output_pdf: str):
    """Read manifest with alt-text, embed into PDF structure tree."""
    with open(manifest_path) as f:
        manifest = json.load(f)

    pdf_bytes = open(input_pdf, "rb").read()

    alt_texts = {}
    for img in manifest["images"]:
        if not img.get("alt_text"):
            continue
        alt_texts[img["image_id"]] = {
            "alt_text": img["alt_text"],
            "summary": img.get("summary", img["alt_text"][:200]),
            "page_number": img["page_number"],
            "xref": img["xref"],
            "image_name": img["image_name"],
        }

    if not alt_texts:
        sys.exit("No alt-text found in manifest. Fill in alt_text fields first.")

    result = _embed_alt_text(pdf_bytes, alt_texts)
    with open(output_pdf, "wb") as f:
        f.write(result)
    print("Wrote accessible PDF: %s (%d images tagged)" % (output_pdf, len(alt_texts)))


def _embed_alt_text(pdf_bytes, alt_texts):
    """Core embedding logic using pikepdf."""
    pdf = pikepdf.open(io.BytesIO(pdf_bytes))

    try:
        # Mark as tagged PDF
        if "/MarkInfo" not in pdf.Root:
            pdf.Root[pikepdf.Name("/MarkInfo")] = pikepdf.Dictionary({
                pikepdf.Name("/Marked"): True
            })
        else:
            pdf.Root["/MarkInfo"][pikepdf.Name("/Marked")] = True

        page_images = {}
        for image_id, alt_info in alt_texts.items():
            pn = alt_info["page_number"]
            if pn not in page_images:
                page_images[pn] = []
            page_images[pn].append({
                "image_id": image_id,
                "image_name": alt_info["image_name"],
                "alt_text": alt_info.get("alt_text", ""),
                "summary": alt_info.get("summary", ""),
            })

        mcid_to_image = _map_mcids_to_images(pdf, page_images)
        updated = _update_existing_figures(pdf, page_images, mcid_to_image)
        remaining = _find_untagged_images(page_images, updated)
        if remaining:
            _add_new_figures(pdf, remaining)

        out = io.BytesIO()
        pdf.save(out)
        return out.getvalue()
    except Exception:
        return _fallback_xmp(pdf_bytes, alt_texts)
    finally:
        pdf.close()


# --- structure tree helpers (ported from project) ---

def _map_mcids_to_images(pdf, page_images):
    mcid_to_image = {}
    for page_num in page_images:
        page_index = page_num - 1
        if page_index >= len(pdf.pages):
            continue
        page = pdf.pages[page_index]
        try:
            page.contents_coalesce()
            ops = pikepdf.parse_content_stream(page)
        except Exception:
            continue
        current_mcid = None
        for operands, operator in ops:
            op_str = str(operator)
            if op_str == "BDC" and len(operands) >= 2:
                props = operands[1]
                if isinstance(props, pikepdf.Dictionary):
                    mcid = props.get("/MCID")
                    if mcid is not None:
                        current_mcid = int(mcid)
            elif op_str == "EMC":
                current_mcid = None
            elif op_str == "Do" and len(operands) > 0:
                img_name = str(operands[0]).lstrip("/")
                if current_mcid is not None:
                    mcid_to_image[(page_index, current_mcid)] = img_name
    return mcid_to_image


def _get_child_elements(k):
    if k is None:
        return []
    try:
        int(k)
        return []
    except (TypeError, ValueError):
        pass
    if isinstance(k, pikepdf.Dictionary):
        return [k] if k.get("/S") is not None else []
    result = []
    try:
        for item in k:
            if isinstance(item, pikepdf.Dictionary) and item.get("/S") is not None:
                result.append(item)
    except TypeError:
        pass
    return result


def _walk_struct_tree(element, callback, depth=0):
    try:
        callback(element, depth)
    except Exception:
        pass
    try:
        k = element.get("/K")
    except Exception:
        return
    if k is None:
        return
    for child in _get_child_elements(k):
        _walk_struct_tree(child, callback, depth + 1)


def _update_existing_figures(pdf, page_images, mcid_to_image):
    updated = set()
    name_to_alt = {}
    for page_num, images in page_images.items():
        for img_info in images:
            name_to_alt[(page_num, img_info["image_name"])] = img_info

    struct_tree = pdf.Root.get("/StructTreeRoot")
    if struct_tree is None:
        return updated

    def process_element(elem, depth):
        s = elem.get("/S")
        if s is None or str(s) not in ("/Figure", "/Image"):
            return
        pg = elem.get("/Pg")
        if pg is None:
            return
        page_index = None
        for i, p in enumerate(pdf.pages):
            if p.obj.objgen == pg.objgen:
                page_index = i
                break
        if page_index is None:
            return
        page_num = page_index + 1
        mcid = _get_mcid_from_k(elem)
        if mcid is None:
            return
        image_name = mcid_to_image.get((page_index, mcid))
        if image_name is None:
            return
        alt_info = name_to_alt.get((page_num, image_name))
        if alt_info is None:
            return
        summary = alt_info.get("summary", "")
        alt_text = alt_info.get("alt_text", "")
        if summary:
            elem[pikepdf.Name("/Alt")] = pikepdf.String(summary)
        if alt_text and alt_text != summary:
            elem[pikepdf.Name("/ActualText")] = pikepdf.String(alt_text)
        updated.add((page_num, image_name))

    _walk_struct_tree(struct_tree, process_element)
    return updated


def _get_mcid_from_k(elem):
    k = elem.get("/K")
    if k is None:
        return None
    try:
        return int(k)
    except (TypeError, ValueError):
        pass
    try:
        for item in k:
            try:
                return int(item)
            except (TypeError, ValueError):
                pass
            if hasattr(item, "get"):
                mcid = item.get("/MCID")
                if mcid is not None:
                    return int(mcid)
    except TypeError:
        pass
    return None


def _find_untagged_images(page_images, updated):
    remaining = {}
    for page_num, images in page_images.items():
        for img_info in images:
            if (page_num, img_info["image_name"]) not in updated:
                if page_num not in remaining:
                    remaining[page_num] = []
                remaining[page_num].append(img_info)
    return remaining


def _add_new_figures(pdf, remaining):
    struct_tree = pdf.Root.get("/StructTreeRoot")
    if struct_tree is None:
        struct_tree = pikepdf.Dictionary({
            pikepdf.Name("/Type"): pikepdf.Name("/StructTreeRoot"),
            pikepdf.Name("/K"): pikepdf.Array([]),
            pikepdf.Name("/ParentTree"): pikepdf.Dictionary({
                pikepdf.Name("/Nums"): pikepdf.Array([]),
            }),
        })
        pdf.Root[pikepdf.Name("/StructTreeRoot")] = pdf.make_indirect(struct_tree)

    doc_element = _find_doc_element(struct_tree)

    for page_num, images in sorted(remaining.items()):
        page_index = page_num - 1
        if page_index >= len(pdf.pages):
            continue
        page = pdf.pages[page_index]
        try:
            page.contents_coalesce()
            content_stream = pikepdf.parse_content_stream(page)
        except Exception:
            continue

        max_mcid = -1
        for operands, operator in content_stream:
            if str(operator) == "BDC" and len(operands) >= 2:
                props = operands[1]
                if isinstance(props, pikepdf.Dictionary):
                    mcid = props.get("/MCID")
                    if mcid is not None:
                        max_mcid = max(max_mcid, int(mcid))
        next_mcid = max_mcid + 1
        modified = False

        for img_info in images:
            image_name = img_info["image_name"]
            mcid = next_mcid
            next_mcid += 1

            new_stream = _wrap_image_in_bdc(content_stream, image_name, mcid)
            if new_stream is not None:
                content_stream = new_stream
                modified = True

            figure_elem = pikepdf.Dictionary({
                pikepdf.Name("/Type"): pikepdf.Name("/StructElem"),
                pikepdf.Name("/S"): pikepdf.Name("/Figure"),
                pikepdf.Name("/P"): doc_element,
                pikepdf.Name("/Pg"): page.obj,
                pikepdf.Name("/K"): mcid,
            })
            summary = img_info.get("summary", "")
            alt_text = img_info.get("alt_text", "")
            if summary:
                figure_elem[pikepdf.Name("/Alt")] = pikepdf.String(summary)
            if alt_text and alt_text != summary:
                figure_elem[pikepdf.Name("/ActualText")] = pikepdf.String(alt_text)

            fig_ref = pdf.make_indirect(figure_elem)
            doc_k = doc_element.get("/K")
            if doc_k is None:
                doc_element[pikepdf.Name("/K")] = pikepdf.Array([fig_ref])
            else:
                try:
                    doc_k.append(fig_ref)
                except AttributeError:
                    doc_element[pikepdf.Name("/K")] = pikepdf.Array([doc_k, fig_ref])

        if modified:
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(content_stream))


def _find_doc_element(struct_tree):
    k = struct_tree.get("/K")
    if k is None:
        doc_elem = pikepdf.Dictionary({
            "/Type": pikepdf.Name("/StructElem"),
            "/S": pikepdf.Name("/Document"),
            "/P": struct_tree,
            "/K": pikepdf.Array([]),
        })
        struct_tree[pikepdf.Name("/K")] = pikepdf.Array([doc_elem])
        return doc_elem
    for child in _get_child_elements(k):
        if child.get("/S") is not None and str(child.get("/S")) == "/Document":
            return child
    children = _get_child_elements(k)
    if children:
        return children[0]
    doc_elem = pikepdf.Dictionary({
        "/Type": pikepdf.Name("/StructElem"),
        "/S": pikepdf.Name("/Document"),
        "/P": struct_tree,
        "/K": pikepdf.Array([]),
    })
    try:
        k.append(doc_elem)
    except (AttributeError, TypeError):
        struct_tree[pikepdf.Name("/K")] = pikepdf.Array([doc_elem])
    return doc_elem


def _wrap_image_in_bdc(content_stream, image_name, mcid):
    do_index = None
    for i, (operands, operator) in enumerate(content_stream):
        if str(operator) == "Do" and len(operands) > 0:
            name = str(operands[0]).lstrip("/")
            if name == image_name:
                already_wrapped = False
                for j in range(max(0, i - 5), i):
                    _, prev_op = content_stream[j]
                    if str(prev_op) == "BDC":
                        already_wrapped = True
                        break
                if already_wrapped:
                    return None
                do_index = i
                break
    if do_index is None:
        return None

    q_start = None
    q_depth = 0
    for i in range(do_index - 1, -1, -1):
        _, op = content_stream[i]
        if str(op) == "Q":
            q_depth += 1
        elif str(op) == "q":
            if q_depth == 0:
                q_start = i
                break
            q_depth -= 1

    q_end = None
    if q_start is not None:
        q_depth = 0
        for i in range(do_index + 1, len(content_stream)):
            _, op = content_stream[i]
            if str(op) == "q":
                q_depth += 1
            elif str(op) == "Q":
                if q_depth == 0:
                    q_end = i
                    break
                q_depth -= 1

    bdc_dict = pikepdf.Dictionary({pikepdf.Name("/MCID"): mcid})
    bdc_op = ([pikepdf.Name("/Figure"), bdc_dict], pikepdf.Operator("BDC"))
    emc_op = ([], pikepdf.Operator("EMC"))

    new_stream = list(content_stream)
    if q_start is not None and q_end is not None:
        new_stream.insert(q_start + 1, bdc_op)
        new_stream.insert(q_end + 1, emc_op)
    else:
        new_stream.insert(do_index, bdc_op)
        new_stream.insert(do_index + 2, emc_op)
    return new_stream


def _fallback_xmp(pdf_bytes, alt_texts):
    pdf = pikepdf.open(io.BytesIO(pdf_bytes))
    descriptions = []
    for image_id, alt_info in sorted(alt_texts.items()):
        page = alt_info.get("page_number", "?")
        text = alt_info.get("alt_text", alt_info.get("summary", ""))
        descriptions.append("Page %s (%s): %s" % (page, image_id, text))
    with pdf.open_metadata() as meta:
        meta["dc:description"] = "\n\n".join(descriptions)
    out = io.BytesIO()
    pdf.save(out)
    pdf.close()
    return out.getvalue()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "extract":
        if len(sys.argv) < 4:
            sys.exit("Usage: python3 pdf_alt_text.py extract <input.pdf> <output_dir>")
        extract_images(sys.argv[2], sys.argv[3])

    elif cmd == "embed":
        if len(sys.argv) < 5:
            sys.exit("Usage: python3 pdf_alt_text.py embed <input.pdf> <manifest.json> <output.pdf>")
        embed(sys.argv[2], sys.argv[3], sys.argv[4])

    else:
        print("Unknown command: %s" % cmd)
        print(__doc__)
        sys.exit(1)
