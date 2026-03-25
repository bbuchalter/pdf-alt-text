"""PDF structure tree modification using pikepdf for alt-text embedding."""

import io
import logging
from typing import Dict, List, Optional, Tuple

import pikepdf

logger = logging.getLogger(__name__)


def embed_alt_text(pdf_bytes: bytes, alt_texts: dict) -> bytes:
    """Embed alt-text into PDF structure tree.

    Args:
        pdf_bytes: Original PDF file bytes
        alt_texts: Dict mapping image_id to {
            'alt_text': str (full description for /ActualText),
            'summary': str (short description for /Alt),
            'page_number': int (1-based),
            'xref': int,
            'image_name': str
        }

    Returns:
        Modified PDF bytes with alt-text embedded
    """
    pdf = pikepdf.open(io.BytesIO(pdf_bytes))

    try:
        _ensure_marked(pdf)

        # Build a mapping: page_number -> [(image_name, alt_text, summary)]
        page_images = {}
        for image_id, alt_info in alt_texts.items():
            page_num = alt_info["page_number"]
            if page_num not in page_images:
                page_images[page_num] = []
            page_images[page_num].append({
                "image_id": image_id,
                "image_name": alt_info["image_name"],
                "alt_text": alt_info.get("alt_text", ""),
                "summary": alt_info.get("summary", ""),
            })

        # Build a mapping: (page_index, mcid) -> image_name from content streams
        mcid_to_image = _map_mcids_to_images(pdf, page_images)

        # Strategy 1: Update existing /Figure elements in the structure tree
        updated = _update_existing_figures(pdf, page_images, mcid_to_image)

        # Strategy 2: For images not yet in structure tree, add new /Figure elements
        remaining = _find_untagged_images(page_images, updated)
        if remaining:
            _add_new_figures(pdf, remaining)

        output = io.BytesIO()
        pdf.save(output)
        return output.getvalue()

    except Exception as e:
        logger.error(f"Structure tree modification failed: {e}", exc_info=True)
        return _fallback_xmp(pdf_bytes, alt_texts)
    finally:
        pdf.close()


def _ensure_marked(pdf):
    """Set /MarkInfo -> {/Marked: true} on document root."""
    if "/MarkInfo" not in pdf.Root:
        pdf.Root[pikepdf.Name("/MarkInfo")] = pikepdf.Dictionary({
            pikepdf.Name("/Marked"): True
        })
    else:
        pdf.Root["/MarkInfo"][pikepdf.Name("/Marked")] = True


def _map_mcids_to_images(pdf, page_images):
    """Build mapping from (page_index, mcid) to image_name by scanning content streams.

    For pages where we have images, find which MCID corresponds to which image
    by looking at BDC/Do/EMC sequences in the content stream.
    """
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

        # Track the current BDC MCID context
        current_mcid = None
        current_tag = None

        for operands, operator in ops:
            op_str = str(operator)

            if op_str == "BDC" and len(operands) >= 2:
                tag = operands[0]
                props = operands[1]
                if isinstance(props, pikepdf.Dictionary):
                    mcid = props.get("/MCID")
                    if mcid is not None:
                        current_mcid = int(mcid)
                        current_tag = str(tag) if tag else None

            elif op_str == "EMC":
                current_mcid = None
                current_tag = None

            elif op_str == "Do" and len(operands) > 0:
                img_name = str(operands[0]).lstrip("/")
                if current_mcid is not None:
                    mcid_to_image[(page_index, current_mcid)] = img_name

    return mcid_to_image


def _get_child_elements(k):
    """Extract child StructElem dicts from a /K value, handling all PDF variants."""
    if k is None:
        return []
    # Single integer MCID — leaf, no children
    try:
        int(k)
        return []
    except (TypeError, ValueError):
        pass
    # Single Dictionary with /S — one child StructElem
    if isinstance(k, pikepdf.Dictionary):
        if k.get("/S") is not None:
            return [k]
        return []
    # Array — filter to StructElem dicts
    result = []
    try:
        for item in k:
            if isinstance(item, pikepdf.Dictionary) and item.get("/S") is not None:
                result.append(item)
            elif hasattr(item, "get") and hasattr(item, "keys"):
                try:
                    if item.get("/S") is not None:
                        result.append(item)
                except Exception:
                    pass
    except TypeError:
        pass
    return result


def _walk_struct_tree(element, callback, depth=0):
    """Recursively walk the structure tree, calling callback for each element."""
    try:
        callback(element, depth)
    except Exception:
        pass

    # Get children
    k = None
    try:
        k = element.get("/K")
    except Exception:
        return

    if k is None:
        return

    children = _get_child_elements(k)

    for child in children:
        _walk_struct_tree(child, callback, depth + 1)


def _update_existing_figures(pdf, page_images, mcid_to_image):
    """Walk the structure tree to find existing /Figure elements and add /Alt text.

    Returns set of (page_num, image_name) pairs that were updated.
    """
    updated = set()

    # Build reverse lookup: image_name -> alt info for each page
    name_to_alt = {}
    for page_num, images in page_images.items():
        for img_info in images:
            name_to_alt[(page_num, img_info["image_name"])] = img_info

    struct_tree = pdf.Root.get("/StructTreeRoot")
    if struct_tree is None:
        return updated

    def process_element(elem, depth):
        nonlocal updated
        try:
            s = elem.get("/S")
            if s is None:
                return
            s_str = str(s)
            if s_str not in ("/Figure", "/Image"):
                return

            # Find this element's page and MCID
            pg = elem.get("/Pg")
            if pg is None:
                return

            # Find page index
            page_index = None
            for i, p in enumerate(pdf.pages):
                if p.obj.objgen == pg.objgen:
                    page_index = i
                    break

            if page_index is None:
                return

            page_num = page_index + 1

            # Get MCID from /K
            mcid = _get_mcid_from_k(elem)
            if mcid is None:
                return

            # Look up which image this MCID corresponds to
            image_name = mcid_to_image.get((page_index, mcid))
            if image_name is None:
                return

            # Check if we have alt-text for this image
            alt_info = name_to_alt.get((page_num, image_name))
            if alt_info is None:
                return

            # Set /Alt and /ActualText
            summary = alt_info.get("summary", "")
            alt_text = alt_info.get("alt_text", "")

            if summary:
                elem[pikepdf.Name("/Alt")] = pikepdf.String(summary)
            if alt_text and alt_text != summary:
                elem[pikepdf.Name("/ActualText")] = pikepdf.String(alt_text)

            updated.add((page_num, image_name))
            logger.info(f"Updated existing {s_str} element: page {page_num}, {image_name}")

        except Exception as e:
            logger.debug(f"Error processing element: {e}")

    _walk_struct_tree(struct_tree, process_element)
    return updated


def _get_mcid_from_k(elem):
    """Extract MCID from a structure element's /K entry."""
    k = elem.get("/K")
    if k is None:
        return None

    # K can be a single integer (the MCID)
    try:
        return int(k)
    except (TypeError, ValueError):
        pass

    # K can be an array containing integers or MCR dicts
    try:
        for item in k:
            try:
                return int(item)
            except (TypeError, ValueError):
                pass
            # MCR dict: {/Type: /MCR, /MCID: N, /Pg: ...}
            if hasattr(item, "get"):
                mcid = item.get("/MCID")
                if mcid is not None:
                    return int(mcid)
    except TypeError:
        pass

    return None


def _find_untagged_images(page_images, updated):
    """Find images that weren't matched to existing structure elements."""
    remaining = {}
    for page_num, images in page_images.items():
        for img_info in images:
            key = (page_num, img_info["image_name"])
            if key not in updated:
                if page_num not in remaining:
                    remaining[page_num] = []
                remaining[page_num].append(img_info)
    return remaining


def _add_new_figures(pdf, remaining):
    """Add new /Figure structure elements for untagged images.

    Wraps image Do operators in BDC/EMC and creates structure elements.
    """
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

    # Find or create a Document element to attach figures to
    doc_element = _find_doc_element(struct_tree)

    for page_num, images in sorted(remaining.items()):
        page_index = page_num - 1
        if page_index >= len(pdf.pages):
            continue

        page = pdf.pages[page_index]

        try:
            page.contents_coalesce()
            content_stream = pikepdf.parse_content_stream(page)
        except Exception as e:
            logger.warning(f"Could not parse content stream for page {page_num}: {e}")
            continue

        max_mcid = _find_max_mcid_in_stream(content_stream)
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

            # Create structure element
            summary = img_info.get("summary", "")
            alt_text = img_info.get("alt_text", "")

            figure_elem = pikepdf.Dictionary({
                pikepdf.Name("/Type"): pikepdf.Name("/StructElem"),
                pikepdf.Name("/S"): pikepdf.Name("/Figure"),
                pikepdf.Name("/P"): doc_element,
                pikepdf.Name("/Pg"): page.obj,
                pikepdf.Name("/K"): mcid,
            })

            if summary:
                figure_elem[pikepdf.Name("/Alt")] = pikepdf.String(summary)
            if alt_text and alt_text != summary:
                figure_elem[pikepdf.Name("/ActualText")] = pikepdf.String(alt_text)

            fig_ref = pdf.make_indirect(figure_elem)

            # Add to doc element's K array
            doc_k = doc_element.get("/K")
            if doc_k is None:
                doc_element[pikepdf.Name("/K")] = pikepdf.Array([fig_ref])
            else:
                try:
                    doc_k.append(fig_ref)
                except AttributeError:
                    doc_element[pikepdf.Name("/K")] = pikepdf.Array([doc_k, fig_ref])

            logger.info(f"Added new /Figure for {image_name} on page {page_num}")

        if modified:
            page.Contents = pdf.make_stream(
                pikepdf.unparse_content_stream(content_stream)
            )


def _find_doc_element(struct_tree):
    """Find the /Document element in the structure tree, or create one."""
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

    # Extract child StructElem dicts from K
    children = _get_child_elements(k)

    for child in children:
        s = child.get("/S")
        if s is not None and str(s) == "/Document":
            return child

    # No Document found — use the first child or create one
    if children and hasattr(children[0], "get"):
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


def _find_max_mcid_in_stream(content_stream):
    """Find the maximum MCID value in a parsed content stream."""
    max_mcid = -1
    for operands, operator in content_stream:
        if str(operator) == "BDC" and len(operands) >= 2:
            props = operands[1]
            if isinstance(props, pikepdf.Dictionary):
                mcid = props.get("/MCID")
                if mcid is not None:
                    max_mcid = max(max_mcid, int(mcid))
    return max_mcid


def _wrap_image_in_bdc(content_stream, image_name, mcid):
    """Wrap an image Do operator in BDC/EMC marked content."""
    # Find the Do operator for this image
    do_index = None
    for i, (operands, operator) in enumerate(content_stream):
        if str(operator) == "Do" and len(operands) > 0:
            name = str(operands[0]).lstrip("/")
            if name == image_name:
                # Check this image isn't already wrapped in BDC
                already_wrapped = False
                for j in range(max(0, i - 5), i):
                    _, prev_op = content_stream[j]
                    if str(prev_op) == "BDC":
                        already_wrapped = True
                        break
                if already_wrapped:
                    return None  # Already tagged
                do_index = i
                break

    if do_index is None:
        return None

    # Find enclosing q/Q block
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

    # Build BDC and EMC operators
    bdc_dict = pikepdf.Dictionary({
        pikepdf.Name("/MCID"): mcid,
    })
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


def _fallback_xmp(pdf_bytes: bytes, alt_texts: dict) -> bytes:
    """Fallback: embed alt-text as XMP metadata if structure tree fails."""
    logger.info("Using XMP metadata fallback for alt-text embedding")
    pdf = pikepdf.open(io.BytesIO(pdf_bytes))

    descriptions = []
    for image_id, alt_info in sorted(alt_texts.items()):
        page = alt_info.get("page_number", "?")
        text = alt_info.get("alt_text", alt_info.get("summary", ""))
        descriptions.append(f"Page {page} ({image_id}): {text}")

    combined = "\n\n".join(descriptions)

    with pdf.open_metadata() as meta:
        meta["dc:description"] = combined

    output = io.BytesIO()
    pdf.save(output)
    pdf.close()
    return output.getvalue()
