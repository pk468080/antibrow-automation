"""Task run inside every profile by open_profiles.py:  run_task(page)

Flow (hard-capped at TOTAL_SECONDS, default 90 s = 1.5 minutes):
  1. open google.com
  2. search the query
  3. on the results (index) page: scroll down, then back up
  4. open the first result
  5. scroll that site down and up, twice
  6. come back to the results (index) page
  7. end
"""
import os
import random
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

# ---- Type your Google search query here ----
# Used when no query is passed from the dashboard or --query.
SEARCH_QUERY_DEFAULT = "suomitoday com"

# ---- Timing ----
TOTAL_SECONDS = 90          # the whole task must finish inside this
SCROLL_STEPS_MAX = 6        # wheel steps per scroll-down
SCROLL_STEP_PIXELS = 500    # pixels per wheel step
SCROLL_STEP_PAUSE_MS = 500  # pause between wheel steps
SITE_SCROLL_ROUNDS = 2      # how many times to scroll the opened website


class Budget:
    """Tracks the overall time limit."""

    def __init__(self, total):
        self.end = time.time() + total

    def left(self):
        return self.end - time.time()

    def ms(self, wanted_ms):
        """A timeout that never runs past the deadline (minimum 1 s)."""
        return int(max(1000, min(wanted_ms, self.left() * 1000)))


def human_scroll(page: Page, budget: Budget, label="page"):
    """Scroll down the page, then back to the top."""
    steps = 0
    for _ in range(SCROLL_STEPS_MAX):
        if budget.left() < 5:
            break
        page.mouse.wheel(0, SCROLL_STEP_PIXELS + random.randint(-100, 150))
        page.wait_for_timeout(SCROLL_STEP_PAUSE_MS + random.randint(0, 300))
        steps += 1

        at_bottom = page.evaluate(
            "window.scrollY + window.innerHeight >= "
            "document.documentElement.scrollHeight - 5"
        )
        if at_bottom:
            break

    print(f"[{label}] Scrolled down in {steps} step(s).")
    page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
    page.wait_for_timeout(800)
    print(f"[{label}] Scrolled back up.")


def accept_google_consent(page: Page):
    """Dismiss Google's cookie/consent dialog if it shows up."""
    for name in ("Reject all", "Accept all", "Hylkää kaikki", "Hyväksy kaikki"):
        try:
            btn = page.get_by_role("button", name=name).first
            if btn.is_visible(timeout=1000):
                btn.click()
                page.wait_for_timeout(800)
                print(f"Consent dialog dismissed ({name}).")
                return
        except Exception:
            continue


def run_task(page: Page):
    budget = Budget(TOTAL_SECONDS)

    SEARCH_QUERY = (
        os.environ.get("SEARCH_QUERY", "").strip()
        or SEARCH_QUERY_DEFAULT.strip()
    )
    if not SEARCH_QUERY:
        print("ERROR: No search query. Set SEARCH_QUERY_DEFAULT at the top of recording.py.")
        return

    # 1. Open google.com
    print("Opening google.com ...")
    try:
        page.goto("https://www.google.com/", wait_until="domcontentloaded",
                  timeout=budget.ms(20000))
    except PlaywrightTimeoutError:
        print("google.com took too long to load. Ending task.")
        return
    accept_google_consent(page)

    # 2. Search
    print("Locating Google search box...")
    search_box = page.locator('textarea[name="q"], input[name="q"]').first
    try:
        search_box.wait_for(state="visible", timeout=budget.ms(15000))
    except PlaywrightTimeoutError:
        print("Search box not found (blocked or layout changed). Ending task.")
        return

    print(f"Searching Google for: {SEARCH_QUERY}")
    search_box.fill(SEARCH_QUERY)
    page.wait_for_timeout(random.randint(300, 700))
    search_box.press("Enter")

    try:
        page.wait_for_load_state("domcontentloaded", timeout=budget.ms(15000))
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(2000)

    if "/sorry/" in page.url:
        print("Google is showing a CAPTCHA / unusual-traffic page. Ending task.")
        return

    index_url = page.url

    # 3. Index page: scroll down, then up
    print("Scrolling the results (index) page...")
    human_scroll(page, budget, label="index")

    # Save a short report of what the results page showed
    try:
        search_results = page.locator("#search").inner_text(timeout=5000)
    except Exception:
        search_results = ""
    results_lower = search_results.lower()
    if "did not match any documents" in results_lower or "no results found for" in results_lower:
        status = "NO RESULTS FOUND"
    elif search_results.strip():
        status = "RESULTS DISPLAYED - MANUAL VERIFICATION REQUIRED"
    else:
        status = "UNABLE TO VERIFY RESULTS"

    report = f"""
GOOGLE INDEXING CHECK
Date: {datetime.now()}

Search query: {SEARCH_QUERY}
Search URL: {index_url}
Result status: {status}

Visible search results:
{search_results[:3000]}
"""
    report_path = Path(__file__).resolve().parent / "google_index_check.txt"
    with open(report_path, "a", encoding="utf-8") as f:
        f.write(report + "\n" + "=" * 60 + "\n")
    print(f"Result status: {status} (report saved to {report_path.name})")

    if budget.left() < 20:
        print("Not enough time left to open the first result. Ending task.")
        return

    # 4. Open the first result
    first_result = page.locator("#search a:has(h3)").first
    try:
        first_result.wait_for(state="visible", timeout=budget.ms(5000))
    except PlaywrightTimeoutError:
        print("No clickable first result found. Ending task.")
        return

    print(f"Opening first result: {first_result.get_attribute('href')}")
    pages_before = len(page.context.pages)
    first_result.scroll_into_view_if_needed()
    page.wait_for_timeout(random.randint(500, 1000))
    first_result.click()
    page.wait_for_timeout(2000)

    site = page
    if len(page.context.pages) > pages_before:   # opened in a new tab
        site = page.context.pages[-1]
        site.bring_to_front()

    try:
        site.wait_for_load_state("domcontentloaded", timeout=budget.ms(15000))
    except PlaywrightTimeoutError:
        print("Website is slow to load, continuing anyway.")
    site.wait_for_timeout(random.randint(1500, 2500))
    print(f"Website opened: {site.url}")

    # 5. Scroll the website down and up, twice
    for i in range(1, SITE_SCROLL_ROUNDS + 1):
        if budget.left() < 12:
            print("Time budget nearly used up, skipping remaining site scrolls.")
            break
        print(f"Website scroll {i} of {SITE_SCROLL_ROUNDS}")
        human_scroll(site, budget, label=f"site-{i}")
        site.wait_for_timeout(random.randint(1000, 2000))

    # 6. Come back to the index page
    print("Returning to the results (index) page...")
    try:
        if site is not page:
            site.close()
            page.bring_to_front()
        else:
            page.go_back(wait_until="domcontentloaded", timeout=budget.ms(10000))
        page.wait_for_timeout(1500)
        print(f"Back on index page: {page.url}")
    except Exception as e:
        print(f"Could not go back cleanly ({type(e).__name__}).")

    # 7. End
    print("Task finished.")