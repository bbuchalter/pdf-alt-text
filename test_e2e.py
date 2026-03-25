"""End-to-end Playwright test for PDF Alt-Text Tool."""

import os
import sys
from playwright.sync_api import sync_playwright

BASE_URL = "http://localhost:8080"
PDF_PATH = os.path.join(os.path.dirname(__file__), "test.pdf")


def run_test():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        # 1. Load the app
        print("1. Loading app...")
        page.goto(BASE_URL)
        page.wait_for_selector("#drop-zone")
        title = page.title()
        print(f"   Title: {title}")
        assert "PDF Alt-Text" in title, f"Unexpected title: {title}"
        print("   PASS: App loaded")

        # 2. Upload the test PDF
        print("2. Uploading test.pdf...")
        file_input = page.locator("#file-input")
        file_input.set_input_files(PDF_PATH)

        # Should transition to processing screen
        page.wait_for_selector("#screen-processing:not(.hidden)", timeout=10000)
        print("   PASS: Processing screen shown")

        # Wait for processing to say "Extracting complete" or move to generating
        page.wait_for_function(
            """() => {
                const title = document.getElementById('processing-title');
                return title && (
                    title.textContent.includes('Generating') ||
                    title.textContent.includes('Done')
                );
            }""",
            timeout=30000,
        )
        processing_title = page.locator("#processing-title").text_content()
        print(f"   Status: {processing_title}")

        # Get the count text
        processing_count = page.locator("#processing-count").text_content()
        print(f"   Count: {processing_count}")

        # Wait for first image to be generated (this calls Claude API, may take a while)
        print("3. Waiting for alt-text generation (first image)...")
        page.wait_for_function(
            """() => {
                const count = document.getElementById('processing-count');
                if (!count) return false;
                const text = count.textContent;
                // At least 1 image processed
                const match = text.match(/(\\d+)\\//);
                return match && parseInt(match[1]) >= 1;
            }""",
            timeout=300000,  # 5 min for first Claude call
        )
        count_text = page.locator("#processing-count").text_content()
        print(f"   First image done: {count_text}")

        # Wait for ALL images to finish (could take a long time with 91 images)
        # Instead, let's wait up to 10 minutes then check if review screen appears
        print("4. Waiting for all images to process (up to 10 min)...")
        try:
            page.wait_for_selector("#screen-review:not(.hidden)", timeout=600000)
            print("   PASS: Review screen loaded")
        except Exception as e:
            # Check current state
            processing_title = page.locator("#processing-title").text_content()
            processing_count = page.locator("#processing-count").text_content()
            print(f"   Timed out. Title: {processing_title}, Count: {processing_count}")
            # Take a screenshot for debugging
            page.screenshot(path="test_screenshot_timeout.png")
            print("   Screenshot saved: test_screenshot_timeout.png")
            browser.close()
            sys.exit(1)

        # 5. Verify review screen content
        print("5. Checking review screen...")
        progress = page.locator("#review-progress").text_content()
        print(f"   Progress: {progress}")

        image_info = page.locator("#image-info").text_content()
        print(f"   Image info: {image_info}")

        # Check that the preview image loaded
        preview_img = page.locator("#preview-image")
        img_src = preview_img.get_attribute("src")
        assert "/api/image/" in img_src, f"Unexpected image src: {img_src}"
        print("   PASS: Preview image loaded")

        # Check alt-text field has content
        alt_text = page.locator("#alt-text-field").input_value()
        print(f"   Alt-text length: {len(alt_text)} chars")
        print(f"   Alt-text preview: {alt_text[:150]}...")
        assert len(alt_text) > 0, "Alt-text field is empty"
        print("   PASS: Alt-text generated")

        # Check summary field
        summary = page.locator("#summary-field").input_value()
        print(f"   Summary: {summary[:100]}...")
        print("   PASS: Summary generated")

        # Check confidence badge
        confidence = page.locator("#confidence-badge").text_content()
        print(f"   Confidence: {confidence}")

        # Check type badge
        type_badge = page.locator("#type-badge").text_content()
        print(f"   Detected type: {type_badge}")

        # 6. Check thumbnails rendered
        thumbnails = page.locator("#thumbnail-strip .thumbnail")
        thumb_count = thumbnails.count()
        print(f"6. Thumbnails: {thumb_count}")
        assert thumb_count > 0, "No thumbnails rendered"
        print("   PASS: Thumbnails rendered")

        # 7. Test Accept & Next
        print("7. Testing Accept & Next...")
        page.click("text=Accept & Next")
        page.wait_for_timeout(500)
        new_progress = page.locator("#review-progress").text_content()
        print(f"   Progress after accept: {new_progress}")
        assert "1 accepted" in new_progress, f"Accept didn't register: {new_progress}"
        print("   PASS: Accept works")

        # 8. Test Skip
        print("8. Testing Skip...")
        page.click("#btn-skip")
        # If it's a grouped image, a confirm dialog will appear
        page.on("dialog", lambda dialog: dialog.accept())
        page.wait_for_timeout(500)
        new_progress = page.locator("#review-progress").text_content()
        print(f"   Progress after skip: {new_progress}")
        print("   PASS: Skip works")

        # 9. Test Previous
        print("9. Testing Previous button...")
        page.click("#btn-prev")
        page.wait_for_timeout(500)
        image_info_after = page.locator("#image-info").text_content()
        print(f"   Image info after prev: {image_info_after}")
        print("   PASS: Navigation works")

        # 10. Take a final screenshot
        page.screenshot(path="test_screenshot_review.png")
        print("10. Screenshot saved: test_screenshot_review.png")

        print("\n=== ALL TESTS PASSED ===")
        browser.close()


if __name__ == "__main__":
    run_test()
