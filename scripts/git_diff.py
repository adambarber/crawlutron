"""Class-free facade re-exporting the typed unified-diff model and parser."""

from __future__ import annotations

from utils.git_diff import DiffFile as DiffFile
from utils.git_diff import DiffHunk as DiffHunk
from utils.git_diff import DiffLine as DiffLine
from utils.git_diff import DiffLineKind as DiffLineKind
from utils.git_diff import DiffParseError as DiffParseError
from utils.git_diff import decode_diff_output as decode_diff_output
from utils.git_diff import parse_unified_diff as parse_unified_diff
