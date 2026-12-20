"""BuildKit v0.35.2 Dockerfile instruction assembly and heredoc classification.

Mirrors parser.Parse and shell.Lex.ProcessWords for heredoc words with finite
linear state, no regex, and functions only (scripts/ is sealed against classes).
"""

from __future__ import annotations

import json
from collections.abc import Iterator

from utils.image_health_model import HeredocScan, LogicalInstruction

_HEREDOC_COMMANDS = frozenset(("add", "copy", "run"))
_DOCKER_WHITESPACE = frozenset("\t\v\f\r ")
_REGEX_SPACE = frozenset(" \t\n\f\r")
_HEREDOC_SPACE = frozenset("\t\r ")
_VALID_DIRECTIVES = frozenset(("syntax", "escape", "check"))
_SPECIAL_PARAMETERS = frozenset("@*#?-$!0")
_GO_SPACE_POINTS = frozenset(
    (0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0x85, 0xA0, 0x1680, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000)
)


def _is_go_space(character: str) -> bool:
    code = ord(character)
    return code in _GO_SPACE_POINTS or 0x2000 <= code <= 0x200A


def _trim_go_space(text: str) -> str:
    start = 0
    end = len(text)
    while start < end and _is_go_space(text[start]):
        start += 1
    while end > start and _is_go_space(text[end - 1]):
        end -= 1
    return text[start:end]


def _ltrim_go_space(text: str) -> str:
    index = 0
    while index < len(text) and _is_go_space(text[index]):
        index += 1
    return text[index:]


def _is_comment(text: str) -> bool:
    trimmed = _ltrim_go_space(text)
    return bool(trimmed) and trimmed[0] == "#"


def _parse_directive(token: str) -> tuple[str, str] | None:
    if not token.startswith("#"):
        return None
    line = _ltrim_go_space(token[1:])
    if not line or not (line[0].isascii() and line[0].isalpha()):
        return None
    index = 1
    while index < len(line) and line[index].isascii() and line[index].isalnum():
        index += 1
    key = line[:index].lower()
    while index < len(line) and line[index] in _REGEX_SPACE:
        index += 1
    if index >= len(line) or line[index] != "=":
        return None
    remainder = line[index + 1 :]
    if not remainder:
        return None
    value = remainder.lstrip(" \t\n\f\r").rstrip(" \t\n\f\r") or remainder[-1]
    if key not in _VALID_DIRECTIVES:
        return None
    return key, value


def _trim_continuation(line: str, escape: str) -> tuple[str, bool]:
    end = len(line)
    while end > 0 and line[end - 1] in " \t":
        end -= 1
    if end > 0 and line[end - 1] == escape:
        escape_index = end - 1
        if escape_index == 0:
            return "", False
        if line[escape_index - 1] != escape:
            return line[:escape_index], False
    return line, True


def _scan_lines(text: str) -> Iterator[str]:
    pieces = text.split("\n")
    if pieces and not pieces[-1]:
        pieces.pop()
    return iter(pieces)


def _extract_builder_flags(line: str, escape: str) -> str:
    position = 0
    length = len(line)
    while True:
        while position < length and _is_go_space(line[position]):
            position += 1
        if position >= length or line[position : position + 2] != "--":
            return line[position:]
        quote = ""
        while position < length:
            character = line[position]
            if character == escape:
                position += 2
            elif quote:
                if character == quote:
                    quote = ""
                position += 1
            elif _is_go_space(character):
                break
            else:
                if character in ("'", '"'):
                    quote = character
                position += 1
        if quote or position >= length:
            return ""
        position += 1


def _split_command(line: str, escape: str) -> tuple[str, str]:
    trimmed = _trim_go_space(line)
    if not trimmed:
        return "", ""
    index = 0
    while index < len(trimmed) and trimmed[index] not in _DOCKER_WHITESPACE:
        index += 1
    command = trimmed[:index]
    while index < len(trimmed) and trimmed[index] in _DOCKER_WHITESPACE:
        index += 1
    return command, _trim_go_space(_extract_builder_flags(trimmed[index:], escape))


def _is_json_array_arguments(arguments: str) -> bool:
    stripped = _ltrim_go_space(arguments)
    if not stripped.startswith("["):
        return False
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return False
    return isinstance(payload, list)


def _scan_possible_heredoc(text: str, index: int) -> tuple[str, int]:
    index += 1
    if index >= len(text) or text[index] != "<":
        return "<", index
    index += 1
    spaces: list[str] = []
    while index < len(text) and text[index] in _HEREDOC_SPACE:
        spaces.append(text[index])
        index += 1
    return "<<" + "".join(spaces), index


def _scan_name(text: str, index: int) -> tuple[str, int]:
    if index < len(text) and text[index].isdecimal():
        start = index
        while index < len(text) and text[index].isdecimal():
            index += 1
        return text[start:index], index
    if index < len(text) and text[index] in _SPECIAL_PARAMETERS:
        return text[index], index + 1
    start = index
    while index < len(text) and (text[index].isalpha() or text[index].isdecimal() or text[index] == "_"):
        index += 1
    return text[start:index], index


def _scan_single_quote(text: str, index: int, raw_quotes: bool) -> tuple[str, int] | None:
    pieces = ["'"] if raw_quotes else []
    index += 1
    while index < len(text):
        character = text[index]
        index += 1
        if character == "'":
            if raw_quotes:
                pieces.append("'")
            return "".join(pieces), index
        pieces.append(character)
    return None


def _scan_double_quote(
    text: str, index: int, raw_quotes: bool, raw_escapes: bool
) -> tuple[str, int, bool] | None:
    pieces = ['"'] if raw_quotes else []
    index += 1
    reset = False
    while index < len(text):
        character = text[index]
        if character == '"':
            index += 1
            if raw_quotes:
                pieces.append('"')
            return "".join(pieces), index, reset
        if character == "$":
            produced = _scan_dollar(text, index, raw_quotes)
            if produced is None:
                return None
            value, index, inner_reset = produced
            reset = reset or inner_reset
            pieces.append(value)
            continue
        index += 1
        if character == "\\":
            if index >= len(text):
                continue
            following = text[index]
            if following in ('"', "$", "\\"):
                if raw_escapes:
                    pieces.append("\\")
                index += 1
                pieces.append(following)
                continue
            if raw_escapes and not raw_quotes:
                pieces.append("\\")
        pieces.append(character)
    return None


def _scan_dollar(text: str, index: int, keep_quotes: bool) -> tuple[str, int, bool] | None:
    index += 1
    if index >= len(text) or text[index] != "{":
        name, index = _scan_name(text, index)
        return ("$" + name if name else "$"), index, False
    index += 1
    if index >= len(text) or text[index] in "{}:":
        return None
    name, index = _scan_name(text, index)
    if index >= len(text):
        return None
    character = text[index]
    index += 1
    if character == "}":
        return "${" + name + "}", index, False
    modifier = character
    if character == ":":
        if index >= len(text):
            return None
        character = text[index]
        index += 1
        modifier = ":" + character
    if character in "+-?#%":
        raw_modifier = character in "#%"
        if modifier.startswith(":") and raw_modifier:
            return None
        result = _scan_stop(text, index, "}", keep_quotes, raw_modifier)
        if result is None:
            return None
        word, index = result[0], result[1]
        return "${" + name + modifier + word + "}", index, True
    if character == "/":
        if index < len(text) and text[index] == "/":
            index += 1
        pattern_result = _scan_stop(text, index, "/", keep_quotes, True)
        if pattern_result is None:
            return None
        pattern, index = pattern_result[0], pattern_result[1]
        replacement_result = _scan_stop(text, index, "}", keep_quotes, True)
        if replacement_result is None:
            return None
        replacement, index = replacement_result[0], replacement_result[1]
        return "${" + name + "/" + pattern + "/" + replacement + "}", index, True
    return None


def _word_add_char(character: str, words: list[str], buffer: list[str], in_word: bool) -> bool:
    if _is_go_space(character):
        if in_word and buffer:
            words.append("".join(buffer))
            buffer.clear()
            return False
        return in_word
    buffer.append(character)
    return True


def _word_flush(words: list[str], buffer: list[str]) -> None:
    if buffer:
        words.append("".join(buffer))
        buffer.clear()


def _scan_special(
    text: str, index: int, character: str, raw_quotes: bool, raw_escapes: bool
) -> tuple[str, int, bool] | None:
    if character == "<":
        produced, index = _scan_possible_heredoc(text, index)
        return produced, index, False
    if character == "$":
        return _scan_dollar(text, index, raw_quotes)
    if character == "'":
        result = _scan_single_quote(text, index, raw_quotes)
        return None if result is None else (result[0], result[1], False)
    return _scan_double_quote(text, index, raw_quotes, raw_escapes)


def _scan_escape(
    text: str,
    index: int,
    raw_escapes: bool,
    buffer: list[str],
    pieces: list[str],
) -> tuple[int, bool]:
    if raw_escapes:
        buffer.append("\\")
        pieces.append("\\")
    if index >= len(text):
        return index, True
    following = text[index]
    buffer.append(following)
    pieces.append(following)
    return index + 1, False


def _scan_stop(
    text: str,
    index: int,
    stop_character: str | None,
    raw_quotes: bool,
    raw_escapes: bool,
) -> tuple[str, int, bool, list[str]] | None:
    pieces: list[str] = []
    words: list[str] = []
    buffer: list[str] = []
    in_word = False
    reset = False
    while index < len(text):
        character = text[index]
        if stop_character is not None and character == stop_character:
            _word_flush(words, buffer)
            return "".join(pieces), index + 1, reset, words
        if character in "<$'\"":
            special = _scan_special(text, index, character, raw_quotes, raw_escapes)
            if special is None:
                return None
            produced, index, inner_reset = special
            pieces.append(produced)
            reset = reset or inner_reset
            if inner_reset:
                buffer = []
            if character == "$":
                for value in produced:
                    in_word = _word_add_char(value, words, buffer, in_word)
            else:
                if produced:
                    buffer.append(produced)
                in_word = True
            continue
        index += 1
        if character == "\\":
            index, ended = _scan_escape(text, index, raw_escapes, buffer, pieces)
            if ended:
                break
            in_word = True
        else:
            in_word = _word_add_char(character, words, buffer, in_word)
            pieces.append(character)
    if stop_character is not None:
        return None
    _word_flush(words, buffer)
    return "".join(pieces), index, reset, words


def _shell_words(text: str, *, raw_quotes: bool, raw_escapes: bool) -> list[str] | None:
    result = _scan_stop(text, 0, None, raw_quotes, raw_escapes)
    return None if result is None else result[3]


def _heredoc_delimiter_rest(word: str) -> str | None:
    index = 0
    while index < len(word) and "0" <= word[index] <= "9":
        index += 1
    if word[index : index + 2] != "<<":
        return None
    index += 2
    if index < len(word) and word[index] == "-":
        index += 1
    while index < len(word) and word[index] in _REGEX_SPACE:
        index += 1
    rest = word[index:]
    if not rest or "<" in rest:
        return None
    return rest


def _is_heredoc_word(word: str) -> bool:
    rest = _heredoc_delimiter_rest(word)
    if rest is None:
        return False
    plain = _shell_words(rest, raw_quotes=False, raw_escapes=False)
    if plain is None or len(plain) != 1:
        return False
    raw = _shell_words(rest, raw_quotes=True, raw_escapes=False)
    return raw is not None and len(raw) == 1


def _carrier_arguments(command: str, arguments: str, escape: str) -> bool:
    lowered = command.lower()
    if lowered == "onbuild":
        if not arguments:
            return False
        child_command, child_arguments = _split_command(arguments, escape)
        if child_command.lower() not in _HEREDOC_COMMANDS:
            return False
        return not _is_json_array_arguments(child_arguments)
    if lowered not in _HEREDOC_COMMANDS:
        return False
    return not _is_json_array_arguments(arguments)


def _instruction_heredoc(text: str, escape: str) -> HeredocScan:
    command, arguments = _split_command(text, escape)
    if not _carrier_arguments(command, arguments, escape):
        return HeredocScan.QUIET
    words = _shell_words(text, raw_quotes=True, raw_escapes=True)
    if words and any(_is_heredoc_word(word) for word in words):
        return HeredocScan.HEREDOC
    return HeredocScan.QUIET


def logical_instructions(text: str) -> Iterator[LogicalInstruction]:
    """Yield assembled Dockerfile instructions, stopping at the first heredoc."""
    lines = _scan_lines(text.removeprefix("\ufeff"))
    directive_done = False
    seen_directives: set[str] = set()
    escape_character = "\\"
    while True:
        try:
            raw = next(lines)
        except StopIteration:
            return
        token = _ltrim_go_space(raw.rstrip("\r\n"))
        if not directive_done:
            parsed = _parse_directive(token)
            if parsed is None:
                directive_done = True
            else:
                key, value = parsed
                if key in seen_directives or (key == "escape" and value not in ("`", "\\")):
                    return
                seen_directives.add(key)
                if key == "escape":
                    escape_character = value
        if _is_comment(token):
            token = ""
        assembled, is_end = _trim_continuation(token, escape_character)
        if is_end and not assembled:
            continue
        unterminated = False
        while not is_end:
            try:
                raw_next = next(lines)
            except StopIteration:
                unterminated = True
                break
            token_next = raw_next.rstrip("\r\n")
            if _is_comment(raw_next) or not _ltrim_go_space(token_next):
                continue
            piece, is_end = _trim_continuation(token_next, escape_character)
            assembled += piece
        scan = _instruction_heredoc(assembled, escape_character)
        yield LogicalInstruction(text=assembled, heredoc=scan, unterminated_continuation=unterminated)
        if scan is HeredocScan.HEREDOC:
            return
