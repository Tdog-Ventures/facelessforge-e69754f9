"""13 Dec 2026 duration/script fixes: spoken numbers, hook dedupe,
word-budget underfill, Wikipedia boilerplate, credit bands on total."""
import asyncio

from backend.app import generation
from backend.app.link_reader import extract_page
from backend.app.render import render_credit_cost
from backend.app.timing import TimingContract


# --- Fix 3: years/numbers spoken, phones/URLs still stripped -------------

def test_year_converted_to_spoken_words():
    out = generation._sanitize_narration(
        "Construction began in 1932 and the bridge opened in 1932."
    )
    assert "nineteen thirty-two" in out
    assert "1932" not in out
    assert "began in nineteen thirty-two" in out


def test_year_range_and_plain_numbers():
    out = generation._sanitize_narration(
        "Built between 1932-1934, the deck sits 503 metres above 21st century traffic."
    )
    assert "nineteen thirty-two to nineteen thirty-four" in out
    assert "five hundred and three" in out
    assert "twenty-first" in out


def test_modern_year_and_decimal():
    out = generation._sanitize_narration("In 2026 it carried 3.5 million cars.")
    assert "twenty twenty-six" in out
    assert "three point five" in out


def test_phone_and_url_still_stripped():
    out = generation._sanitize_narration(
        "Call 0431 045 653 or visit https://example.com/deals today for 50 percent off."
    )
    assert "0431" not in out and "653" not in out
    assert "example" not in out.lower() or "website" in out.lower()
    assert "fifty" in out  # the real number survives as words


# --- Fix 4: hook dedupe + underfill rewrite -------------------------------

def test_duplicated_opening_hook_dropped():
    text = "What if a bridge could talk? What if a bridge could talk? It would tell stories."
    out = generation._dedupe_opening_hook(text, "What if a bridge could talk?")
    assert out.count("What if a bridge could talk?") == 1
    assert "tell stories" in out


def test_distinct_opening_kept():
    text = "Bridges connect cities. This one connects a nation."
    assert generation._dedupe_opening_hook(text) == text


def test_underfill_rewrite_reaches_window(monkeypatch):
    target_words = 445  # ~178s narration at 150wpm
    drafts = [
        " ".join(["word"] * 384),  # the 14%-short draft Troy saw
        " ".join(["word"] * 410),
        " ".join(["word"] * 445),
    ]
    calls = []

    async def fake_llm(_system, _user, cache_key=""):
        calls.append(cache_key)
        idx = min(len(calls) - 1, len(drafts) - 1)
        return {
            "hook_option_one": "Hook",
            "hook_option_two": "Hook 2",
            "hook_option_three": "Hook 3",
            "selected_hook": "Hook",
            "full_script": drafts[idx],
            "retention_beats": [],
            "cta_block": "Subscribe",
        }

    monkeypatch.setattr(generation, "_llm_json", fake_llm)
    coerced = {"full_script": drafts[0], "selected_hook": "Hook"}
    result = asyncio.run(generation._rewrite_to_word_budget(coerced, target_words, "test-underfill"))
    low, high = generation._word_window(target_words)
    words = generation._script_words(result["full_script"])
    assert low <= words <= high
    assert len(calls) >= 2  # kept rewriting past the old 2-attempt stop


# --- Fix 5: Wikipedia boilerplate -----------------------------------------

WIKI_FIXTURE = """
<html class="client-nojs vector-feature-language-in-header-enabled"><head><title>Sydney Harbour Bridge - Wikipedia</title></head><body class="mediawiki skin-vector-2022">
<div class="mw-jump-link"><a href="#content">Jump to content</a></div>
<div id="mw-navigation"><div class="vector-header">Search Sydney Harbour Bridge 65 languages Afrikaans العربية Čeština</div></div>
<div id="mw-content-text"><div class="mw-parser-output">
<p>The Sydney Harbour Bridge is a steel through arch bridge in Sydney, Australia.
Construction began in 1923 and the bridge opened in 1932.</p>
<div id="toc" class="toc">Contents 1 History 2 Design</div>
<p>The bridge carries rail, vehicular, bicycle and pedestrian traffic.</p>
<ol class="reflist"><li>Reference one</li></ol>
</div></div>
<div class="catlinks">Categories: Bridges in Sydney</div>
</body></html>
"""


def test_wikipedia_boilerplate_absent_article_present():
    page = extract_page(WIKI_FIXTURE)
    text = page["text"]
    assert "Jump to content" not in text
    assert "65 languages" not in text
    assert "Afrikaans" not in text
    assert "Contents 1 History" not in text
    assert "Reference one" not in text
    assert "steel through arch bridge" in text
    assert "opened in 1932" in text


# --- Fix 2: total vs narration; credit bands key off total ----------------

def test_timing_keeps_total_and_derives_narration():
    timing = TimingContract.from_project({"target_duration": 180})
    assert timing.target_seconds == 180
    assert timing.narration_seconds == 180  # Pride2/Astra#1: intro 0s
    timing90 = TimingContract.from_project({"target_duration": 90})
    assert timing90.target_seconds == 90
    assert timing90.narration_seconds == 90  # Pride2/Astra#1: intro 0s


def test_credit_bands_key_off_total_duration():
    assert render_credit_cost(90) == 6
    assert render_credit_cost(180) == 7
    assert render_credit_cost(181) == 23
    assert render_credit_cost(1800) == 23
    assert render_credit_cost(3600) == 46
    assert render_credit_cost(None) == 7
