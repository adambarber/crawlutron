"""Page classification: phrases, structural markers, taxonomy, status resolution and memory bounds."""

import pytest

from crawlutron.extraction.classify import (
    CLASSIFICATION_SIGNATURES,
    classify_page,
    classify_page_with_evidence,
)
from crawlutron.vocabulary.taxonomy import (
    BROWSER_BLOCKED_CLASSIFICATIONS,
    FAILED_CLASSIFICATIONS,
    HTTP_BLOCKED_CLASSIFICATIONS,
    CrawlClassification,
)
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT


async def test_single_soft_phrase_does_not_classify():
    """A benign page mentioning one phrase must stay rendered."""
    assert (
        await classify_page(
            "<html><body>Sorry, too many requests. Enjoy the rest of our site.</body></html>",
            None,
        )
        == "rendered"
    )


async def test_corroborated_soft_phrases_classify():
    html = "<html><title>429 Too Many Requests</title><body>rate limit exceeded</body></html>"
    assert await classify_page(html, "rate limit exceeded", title="429 Too Many Requests") == "rate_limited"


async def test_structural_cloudflare_marker_in_script_is_detected():
    html = "<html><head><script>window._cf_chl_opt = {};</script></head><body>ok</body></html>"
    assert await classify_page(html, "ok") == "bot_challenge_detected"


async def test_captcha_plumbing_marker():
    assert await classify_page('<form><div class="g-recaptcha" data-sitekey="x"></div></form>', "") == (
        "captcha_detected"
    )


async def test_access_denied_with_login_prompt_still_login_wall():
    # Two distinct signals corroborate; top-priority (login_required) wins.
    assert await classify_page(None, "Access denied - please sign in to continue") == "login_required"


async def test_benign_stays_rendered():
    assert await classify_page("<html><body>Welcome to our site</body></html>", "Welcome to our site") == (
        "rendered"
    )


async def test_classify_unchanged_after_refactor():
    from crawlutron.extraction.classify import classify_page

    # spoof attempt still neutralized
    assert (
        await classify_page("<!-- access denied --><body>Welcome to our site</body>", "Welcome to our site")
        == "rendered"
    )
    # one hard phrase alone no longer classifies; two independent signals do
    assert await classify_page("<body>access denied</body>", "access denied") == "rendered"
    assert (
        await classify_page(
            "<body>Access denied. 403 forbidden.</body></html>", "Access denied. 403 forbidden."
        )
        == "access_denied"
    )


_GROUPINGS = (
    HTTP_BLOCKED_CLASSIFICATIONS,
    BROWSER_BLOCKED_CLASSIFICATIONS,
    FAILED_CLASSIFICATIONS,
)


class TestClassificationComments:
    def test_html_without_script_style_signal(self):
        classification, evidence = classify_page_with_evidence(
            "<html><!-- access denied --></html>",
            "clean visible text",
        )
        assert classification == "rendered"

    def test_html_visible_signal_detected(self):
        # Visible (non-comment) block signals in the extracted text are detected via the
        # visible-text haystack (classify consumes Extraction.text); one phrase stays rendered.
        classification, evidence = classify_page_with_evidence(
            "<html><body>Access denied. 403 forbidden.</body></html>",
            "Access denied. 403 forbidden.",
        )
        assert classification == "access_denied"
        assert evidence[0]["source"] == "visible_text"


class TestClassifyHtmlComments:
    async def test_comment_only_signal_is_not_classified(self):
        html = "<html><!-- access denied --></html>"
        # The signature lives ONLY inside an HTML comment (not user-visible). It must NOT force a block
        # classification.
        assert await classify_page(html, "clean visible text") == "rendered"

    async def test_html_comment_cannot_spoof_any_signature(self):
        # Every declared signature inside a comment: derived, so a new signature is
        # spoofed here the moment it is declared, and the page must stay rendered.
        every_signature = " ".join(
            signature for _classification, signatures in CLASSIFICATION_SIGNATURES for signature in signatures
        )
        html = f"<html><!-- {every_signature} --><body>Welcome to our site</body></html>"
        assert await classify_page(html, "Welcome to our site") == "rendered"

    async def test_visible_signal_still_classified(self):
        # Regression guard: signals in VISIBLE text must still be detected -- with
        # corroboration; one phrase alone stays rendered.
        html = "<html><body>Access denied. 403 forbidden.</body></html>"
        assert await classify_page("<html><body>access denied</body></html>", "access denied") == "rendered"
        assert await classify_page(html, "Access denied. 403 forbidden.") == "access_denied"


def test_wire_classification_literal_matches_the_enum():
    """``Classification`` IS the enum now -- one declaration, no second copy.

    The historical shape (a hand-maintained Literal that could drift) died in
    the unification: the alias is the class itself, so drift is unrepresentable.
    """
    from crawlutron.models.taxonomy import Classification

    assert Classification is CrawlClassification
    assert {member.value for member in Classification} == {m.value for m in CrawlClassification}


def test_no_single_signal_decides_any_declared_class():
    decided_by_one_signal = set()
    for classification, phrases in CLASSIFICATION_SIGNATURES:
        verdict, _ = classify_page_with_evidence(f"<html><body>{phrases[0]}</body></html>", phrases[0])
        if verdict == classification:
            decided_by_one_signal.add(classification)
    assert not decided_by_one_signal, decided_by_one_signal


@pytest.mark.parametrize(
    ("signature",),
    [(phrases[0],) for _classification, phrases in CLASSIFICATION_SIGNATURES],
    ids=lambda value: value.replace(" ", "-"),
)
def test_one_uncorroborated_signal_of_any_declared_class_stays_rendered(signature):
    verdict, evidence = classify_page_with_evidence(f"<html><body>{signature}</body></html>", signature)
    assert verdict == "rendered"
    assert evidence and evidence[0]["source"] == "uncorroborated_prose"
    assert evidence[0]["signature"] == signature


def test_a_clean_render_carries_no_evidence():
    verdict, evidence = classify_page_with_evidence("<html><body>Welcome to our site</body></html>", "")
    assert verdict == "rendered"
    assert evidence == []


def test_the_readme_states_the_derived_count():
    readme = read_file_text(REPO_ROOT / "README.md")
    assert f"all {len(CLASSIFICATION_SIGNATURES)} prose signature classes" in readme


class TestStructuralMarkerEvidence:
    """The structural pass reports context from the haystack it matched, and names it."""

    def test_a_marker_seen_in_extracted_text_slices_its_context_from_that_text(self):
        html = "<html><body><p>Hello</p></body></html>"
        classification, evidence = classify_page_with_evidence(html, "please complete g-recaptcha")
        assert classification == "captcha_detected"
        assert evidence[0]["source"] == "visible_text"
        assert "g-recaptcha" in evidence[0]["context"]
        assert "<p>" not in evidence[0]["context"]

    def test_a_marker_with_no_html_at_all_still_carries_context(self):
        classification, evidence = classify_page_with_evidence(None, "hcaptcha is required")
        assert classification == "captcha_detected"
        assert evidence[0]["source"] == "visible_text"
        assert "hcaptcha" in evidence[0]["context"]

    def test_a_marker_at_the_first_byte_yields_its_whole_context(self):
        classification, evidence = classify_page_with_evidence(None, "g-recaptcha")
        assert classification == "captcha_detected"
        assert evidence[0]["context"] == "g-recaptcha"

    def test_a_marker_seen_in_raw_html_is_reported_once_from_the_html(self):
        html = "<html><head><script>window._cf_chl_opt = {};</script></head><body>ok</body></html>"
        classification, evidence = classify_page_with_evidence(html, "ok")
        assert classification == "bot_challenge_detected"
        assert len(evidence) == 1
        assert evidence[0]["source"] == "structural_marker"
        assert "_cf_chl_opt" in evidence[0]["context"]

    def test_uppercase_text_still_matches_and_reports_lowered_text_context(self):
        classification, evidence = classify_page_with_evidence("", "HCAPTCHA CHALLENGE")
        assert classification == "captcha_detected"
        assert "hcaptcha" in evidence[0]["context"]

    def test_a_marker_in_both_haystacks_is_reported_from_the_visible_text(self):
        html = "<html><body><p>g-recaptcha</p></body></html>"
        classification, evidence = classify_page_with_evidence(html, "please complete g-recaptcha")
        assert classification == "captcha_detected"
        assert evidence[0]["source"] == "visible_text"
        assert "<p>" not in evidence[0]["context"]


class TestHtmlProseHaystack:
    """The html-without-script-style source reads the HTML a reader actually sees."""

    def test_markup_only_block_signals_classify_from_the_html_prose(self):
        html = "<html><body><p>access denied</p><p>403 forbidden</p></body></html>"
        classification, evidence = classify_page_with_evidence(html, "")
        assert classification == "access_denied"
        assert evidence[0]["source"] == "html_without_script_style"

    def test_a_commented_out_signature_never_reaches_the_html_prose(self):
        html = "<html><!-- access denied 403 forbidden --><body>Welcome</body></html>"
        classification, evidence = classify_page_with_evidence(html, "Welcome to our site")
        assert classification == "rendered"
        assert all(row["source"] != "html_without_script_style" for row in evidence)

    def test_a_script_body_signature_never_reaches_the_html_prose(self):
        script = "<script>throw new Error('access denied 403 forbidden')</script>"
        html = f"<html>{script}<body>Welcome</body></html>"
        classification, evidence = classify_page_with_evidence(html, "Welcome to our site")
        assert classification == "rendered"
        assert all(row["source"] != "html_without_script_style" for row in evidence)

    def test_a_style_body_signature_never_reaches_the_html_prose(self):
        html = "<html><style>/* access denied 403 forbidden */</style><body>Welcome</body></html>"
        classification, evidence = classify_page_with_evidence(html, "Welcome to our site")
        assert classification == "rendered"
        assert all(row["source"] != "html_without_script_style" for row in evidence)

    def test_an_unclosed_comment_hides_the_rest_of_the_document(self):
        html = "<html><!-- access denied 403 forbidden <body>Welcome</body></html>"
        classification, _evidence = classify_page_with_evidence(html, "Welcome to our site")
        assert classification == "rendered"

    def test_a_script_tag_inside_a_comment_is_still_a_comment(self):
        html = "<html><!-- <script> --><body>access denied 403 forbidden</body></html>"
        classification, evidence = classify_page_with_evidence(html, "")
        assert classification == "access_denied"
        assert evidence[0]["source"] == "html_without_script_style"

    def test_uppercase_script_markup_is_still_stripped(self):
        html = "<HTML><SCRIPT>access denied 403 forbidden</SCRIPT><BODY>Welcome</BODY></HTML>"
        classification, _evidence = classify_page_with_evidence(html, "Welcome to our site")
        assert classification == "rendered"

    def test_the_visible_hit_wins_over_an_earlier_html_duplicate(self):
        classification, evidence = classify_page_with_evidence(
            "<p>access denied</p>", "The page said: access denied. 403 forbidden."
        )
        assert classification == "access_denied"
        assert evidence[0]["source"] == "visible_text"

    def test_a_comment_between_fragments_cannot_manufacture_a_signature(self):
        # "acc" + "ess denied" is two innocent fragments, not prose: a dropped
        # comment is a token boundary, so the lone 403 stays a single signal.
        html = "<html><body>acc<!--x-->ess denied</body></html>"
        classification, evidence = classify_page_with_evidence(html, "403 forbidden")
        assert classification == "rendered"
        assert evidence and evidence[0]["source"] == "uncorroborated_prose"
        assert evidence[0]["signature"] == "403 forbidden"

    def test_a_script_body_between_fragments_cannot_manufacture_a_signature(self):
        html = "<html><body>acc<script>var x = 1</script>ess denied</body></html>"
        classification, evidence = classify_page_with_evidence(html, "403 forbidden")
        assert classification == "rendered"
        assert evidence and evidence[0]["signature"] == "403 forbidden"

    def test_prose_on_both_sides_of_a_script_element_is_joined(self):
        # A script element is a boundary, not a word break: once its closing '>'
        # is consumed, the text around it reads as contiguous prose.
        html = "<html><body>access<script>var x = 1</script> denied</body></html>"
        classification, _evidence = classify_page_with_evidence(html, "403 forbidden")
        assert classification == "access_denied"

    def test_an_unclosed_opener_inside_a_quoted_attribute_is_a_known_blind_spot(self):
        # The scanner is text-based: an opener inside an attribute value hides
        # the rest of the document. Pinned limitation, not a fix.
        html = '<div title="<!--">access denied 403 forbidden</div>'
        classification, evidence = classify_page_with_evidence(html, "")
        assert classification == "rendered"
        assert all(row["source"] != "html_without_script_style" for row in evidence)
