"""F4 chunker rows R1-R4, R6: stable ids, exact ATX offsets, cap/resume, adversarial inputs."""

from __future__ import annotations

import ast
import inspect
from collections.abc import Sequence

import pytest

from crawlutron.models.content_chunk import ContentChunk
from crawlutron.service.unified_shaping import build_unified_result
from tests._result_builders import engine_result

URL = "https://example.com/a"


def _assert_exact_offsets(markdown: str, chunks: Sequence[ContentChunk]) -> None:
    for chunk in chunks:
        start = chunk["char_offsets"]["start"]
        end = chunk["char_offsets"]["end"]
        assert markdown[start:end] == chunk["text"]


def test_r1_chunk_id_is_stable_and_changes_with_content_or_heading_path():
    from crawlutron.extraction.chunking import chunk_id_for, chunk_markdown

    first = chunk_id_for(URL, ["Intro"], "hash-1")
    assert first == chunk_id_for(URL, ["Intro"], "hash-1")
    assert first != chunk_id_for(URL, ["Intro"], "hash-2")
    assert first != chunk_id_for(URL, ["Other"], "hash-1")
    assert first != chunk_id_for("https://example.com/b", ["Intro"], "hash-1")

    a = chunk_markdown("# Intro\nhello world\n", url=URL).chunks[0]
    b = chunk_markdown("# Intro\nhello worlx\n", url=URL).chunks[0]
    again = chunk_markdown("# Intro\nhello world\n", url=URL).chunks[0]
    assert a["chunk_id"] == again["chunk_id"]
    assert a["content_hash"] == again["content_hash"]
    assert a["chunk_id"] != b["chunk_id"]
    assert a["content_hash"] != b["content_hash"]


def test_r2_atx_split_exact_offsets_contiguous_ordinals_and_preamble_path():
    from crawlutron.extraction.chunking import chunk_markdown

    markdown = "Preamble line.\n\n# Title\nintro\n\n## Details\nmore\n\n### Deep\nlast\n\n# Next\nend\n"
    result = chunk_markdown(markdown, url=URL)
    chunks = result.chunks
    assert [chunk["heading_path"] for chunk in chunks] == [
        [],
        ["Title"],
        ["Title", "Details"],
        ["Title", "Details", "Deep"],
        ["Next"],
    ]
    assert [chunk["chunk_ordinal"] for chunk in chunks] == list(range(len(chunks)))
    _assert_exact_offsets(markdown, chunks)
    assert chunks[0]["text"].startswith("Preamble line.")
    assert chunks[1]["text"].startswith("# Title")
    assert not result.truncated
    assert result.next_offset is None


def test_r3_token_count_heuristic_and_oversized_section_split_keeps_offsets():
    from crawlutron.extraction.chunking import chunk_markdown
    from crawlutron.vocabulary.limits import MAX_CHUNK_CHARS

    sample = "Hello, world!  It's a test--really.\n"
    first = chunk_markdown(sample, url=URL).chunks[0]
    second = chunk_markdown(sample, url=URL).chunks[0]
    assert first["token_count"] == 13
    assert second["token_count"] == first["token_count"]

    markdown = "# Huge\n" + ("word " * (MAX_CHUNK_CHARS // 2)) + "\n"
    result = chunk_markdown(markdown, url=URL)
    assert len(result.chunks) >= 2
    assert all(len(chunk["text"]) <= MAX_CHUNK_CHARS for chunk in result.chunks)
    assert [chunk["chunk_ordinal"] for chunk in result.chunks] == list(range(len(result.chunks)))
    assert all(chunk["heading_path"] == ["Huge"] for chunk in result.chunks)
    assert result.chunks[0]["char_offsets"]["start"] == 0
    assert result.chunks[-1]["char_offsets"]["end"] == len(markdown)
    _assert_exact_offsets(markdown, result.chunks)
    for index, chunk in enumerate(result.chunks[1:], start=1):
        assert chunk["char_offsets"]["start"] == result.chunks[index - 1]["char_offsets"]["end"]


def test_r4_cap_truncates_and_next_offset_resumes_the_tail():
    from crawlutron.extraction.chunking import chunk_markdown
    from crawlutron.vocabulary.limits import MAX_CHUNKS_PER_PAGE

    total = MAX_CHUNKS_PER_PAGE + 3
    markdown = "".join(f"# H{i}\nbody {i}\n" for i in range(total))
    first_page = chunk_markdown(markdown, url=URL)
    assert len(first_page.chunks) == MAX_CHUNKS_PER_PAGE
    assert first_page.truncated is True
    omitted_start = markdown.index(f"# H{MAX_CHUNKS_PER_PAGE}\n")
    assert first_page.next_offset == omitted_start

    resumed = chunk_markdown(markdown, url=URL, start_offset=omitted_start)
    assert resumed.truncated is False
    assert resumed.next_offset is None
    assert [chunk["heading_path"] for chunk in resumed.chunks] == [
        [f"H{i}"] for i in range(MAX_CHUNKS_PER_PAGE, total)
    ]
    assert [chunk["chunk_ordinal"] for chunk in resumed.chunks] == list(range(len(resumed.chunks)))
    assert resumed.chunks[0]["char_offsets"]["start"] == omitted_start
    assert resumed.chunks[-1]["char_offsets"]["end"] == len(markdown)
    _assert_exact_offsets(markdown, resumed.chunks)


def test_r6_markdown_none_yields_no_chunks():
    from crawlutron.models.crawl_chunking_config import CrawlChunkingConfig

    item = engine_result(URL, "rendered", markdown=None)
    shaped = build_unified_result(item, chunking=CrawlChunkingConfig())
    assert shaped.chunks is None


def test_r6_hashtags_and_fenced_code_do_not_split_and_non_ascii_offsets_are_exact():
    from crawlutron.extraction.chunking import chunk_markdown

    markdown = "# Real\n#not-a-heading\n```\n# inside fence\n```\n\n## Café ☕\nnäive ↑ text\n"
    result = chunk_markdown(markdown, url=URL)
    assert [chunk["heading_path"] for chunk in result.chunks] == [["Real"], ["Real", "Café ☕"]]
    assert len(result.chunks) == 2
    second_start = markdown.index("## Café ☕")
    assert result.chunks[1]["char_offsets"]["start"] == second_start
    _assert_exact_offsets(markdown, result.chunks)
    assert "näive ↑ text" in result.chunks[1]["text"]
    assert "# inside fence" in result.chunks[0]["text"]


def test_r2_start_offset_must_be_zero_or_a_section_boundary():
    from crawlutron.extraction.chunking import chunk_markdown

    markdown = "# A\nbody a\n\n# B\nbody b\n"
    with pytest.raises(ValueError, match="start_offset must be 0 or a section boundary"):
        chunk_markdown(markdown, url=URL, start_offset=3)
    resumed = chunk_markdown(markdown, url=URL, start_offset=markdown.index("# B"))
    assert [chunk["heading_path"] for chunk in resumed.chunks] == [["B"]]


def test_r6_identical_sections_share_chunk_id_but_keep_offsets_and_ordinals():
    from crawlutron.extraction.chunking import chunk_markdown

    markdown = "# Same\nidentical\n# Other\nx\n# Same\nidentical\n"
    chunks = chunk_markdown(markdown, url=URL).chunks
    assert [chunks[0]["chunk_id"], chunks[2]["chunk_id"]] == [chunks[0]["chunk_id"]] * 2
    assert chunks[0]["char_offsets"] != chunks[2]["char_offsets"]
    assert [chunk["chunk_ordinal"] for chunk in chunks] == [0, 1, 2]
    _assert_exact_offsets(markdown, chunks)


def test_r6_backtick_fence_info_cannot_contain_backtick_and_tilde_allows_it():
    from crawlutron.extraction.chunking import chunk_markdown

    invalid = "# Before\n```py`x\n# Heading After Invalid Fence\n"
    assert [chunk["heading_path"] for chunk in chunk_markdown(invalid, url=URL).chunks] == [
        ["Before"],
        ["Heading After Invalid Fence"],
    ]
    tilted = "# Before\n~~~py`x\n# Fenced Heading\n~~~\n# After\n"
    result = chunk_markdown(tilted, url=URL)
    assert [chunk["heading_path"] for chunk in result.chunks] == [["Before"], ["After"]]
    assert "# Fenced Heading" in result.chunks[0]["text"]


def test_quiet_chunker_imports_no_lxml_and_no_tokenizer_dependency():
    from crawlutron.extraction import chunking

    tree = ast.parse(inspect.getsource(chunking))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    forbidden = {"lxml", "tiktoken", "transformers", "tokenizers", "sentencepiece"}
    assert not roots & forbidden
