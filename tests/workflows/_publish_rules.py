"""Publish doors: the empty-token guard and cache-free ancestry."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from tests.workflows._cache_keys import CACHE_ENDPOINTS
from tests.workflows._model import Job, Step, Workflow
from tests.workflows._policy import Finding, RuleId

_PUBLISH_ACTION = "gh-action-pypi-publish"
# Actions whose sole purpose is restoring or saving a build cache.
_CACHE_ACTIONS = (*CACHE_ENDPOINTS, "/actions/prepare")
_SECRET_EXPRESSION = re.compile(r"\$\{\{\s*secrets\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_STRUCTURE = re.compile(r"\b(if|then|elif|else|fi)\b")
_EXPANSION = re.compile(r"\$\{\{")
_EXIT_NONZERO = re.compile(r"\bexit\s+[1-9]\d*\b")
_ERROR_ANNOTATION = re.compile(r"::error::")
_AND_BRACE = re.compile(r"\s*\]?\s*&&\s*\{")
_COMMENT_START = " \t\n;&|("


def _publish_step(job: Job) -> Step | None:
    """The first direct publish step in the job, when it has one."""
    return next((step for step in job.steps if step.uses and _PUBLISH_ACTION in step.uses), None)


def _secret_from(publish: Step) -> str | None:
    """The repository secret the publish step authenticates with."""
    password = publish.with_.get("password")
    if not isinstance(password, str):
        return None
    match = _SECRET_EXPRESSION.fullmatch(password.strip())
    return match.group(1) if match else None


def _bound_names(step: Step, secret: str) -> tuple[str, ...]:
    """Env names this step binds from the secret, so its script never sees the expression."""
    names: list[str] = []
    for name, value in step.env.items():
        if not isinstance(value, str):
            continue
        match = _SECRET_EXPRESSION.fullmatch(value.strip())
        if match and match.group(1) == secret:
            names.append(name)
    return tuple(names)


def _zero_test(name: str) -> re.Pattern[str]:
    """The `-z` presence test for a bound secret, default-expansion forms included."""
    braced = rf"\$\{{{re.escape(name)}(?::-?[^}}]*)?\}}"
    bare = rf"\${re.escape(name)}"
    return re.compile(rf'-z\s+"(?:{braced}|{bare})"')


def _expansion(name: str) -> re.Pattern[str]:
    return re.compile(rf"\$\{{?{re.escape(name)}\b")


@dataclass
class _IfFrame:
    """One open `if` while the block parser walks a run's structure."""

    start: int
    condition: int | None = None
    branch: int | None = None
    end: int | None = None


@dataclass(frozen=True)
class _IfBlock:
    """One complete `if ... fi` block: its full span and the parts a guard cares about."""

    open: int
    close: int
    condition: tuple[int, int]
    branch: tuple[int, int]


def _masked(run: str, *, quotes: bool = True) -> str:
    """Comment text blanked, quoted spans too when `quotes`, so neither is structure."""
    out: list[str] = []
    quote = ""
    index = 0
    while index < len(run):
        char = run[index]
        if char == "#" and not quote and (index == 0 or run[index - 1] in _COMMENT_START):
            end = run.find("\n", index)
            end = len(run) if end == -1 else end
            out.extend(" " * (end - index))
            index = end
            continue
        if quote:
            if char == quote:
                quote = ""
            out.append("\n" if char == "\n" else (" " if quotes else char))
        elif char in "'\"":
            quote = char
            out.append(" " if quotes else char)
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _if_blocks(run: str) -> list[_IfBlock]:
    """Every complete `if ... fi` block in a run, with its condition and then-branch."""
    blocks: list[_IfBlock] = []
    frames: list[_IfFrame] = []
    for match in _STRUCTURE.finditer(_masked(run)):
        word = match.group(1)
        if word == "if":
            frames.append(_IfFrame(match.start()))
        elif word == "fi" and frames:
            frame = frames.pop()
            end = frame.end if frame.end is not None else match.start()
            if frame.condition is not None and frame.branch is not None:
                condition = (frame.start, frame.condition)
                blocks.append(_IfBlock(frame.start, match.end(), condition, (frame.branch, end)))
        elif word == "then" and frames and frames[-1].condition is None:
            frames[-1].condition = match.start()
            frames[-1].branch = match.end()
        elif word in ("elif", "else") and frames and frames[-1].branch is not None:
            frames[-1].end = match.start()
    return blocks


def _nested(test: tuple[int, int], blocks: list[_IfBlock], own: int) -> bool:
    """True when the presence test sits inside a different `if ... fi` block."""
    return any(block.open < test[0] < block.close for block in blocks if block.open != own)


def _brace_branch(structure: str, test_end: int) -> tuple[int, int] | None:
    """The `{ ... }` branch after a `-z ... && {` test, when that idiom is used."""
    match = _AND_BRACE.match(structure, test_end)
    if match is None:
        return None
    depth = 0
    expansions = 0
    for index in range(match.end() - 1, len(structure)):
        char = structure[index]
        if char == "{" and index > 0 and structure[index - 1] == "$":
            expansions += 1
        elif char == "}" and expansions:
            expansions -= 1
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return (match.end(), index)
    return None


def _guard_branches(run: str, names: tuple[str, ...]) -> list[tuple[tuple[int, int], tuple[int, int], bool]]:
    """(presence-test, branch, nested) spans for every `-z` guard in a run."""
    found: list[tuple[tuple[int, int], tuple[int, int], bool]] = []
    blocks = _if_blocks(run)
    visible = _masked(run, quotes=False)
    structure = _masked(run)
    for block in blocks:
        text = run[block.condition[0] : block.condition[1]]
        for name in names:
            match = _zero_test(name).search(text)
            if match is None:
                continue
            test = (block.condition[0] + match.start(), block.condition[0] + match.end())
            found.append((test, block.branch, _nested(test, blocks, block.open)))
            break
    for name in names:
        for match in _zero_test(name).finditer(visible):
            if any(block.condition[0] <= match.start() < block.condition[1] for block in blocks):
                continue
            branch = _brace_branch(structure, match.end())
            if branch is not None:
                test = (match.start(), match.end())
                found.append((test, branch, _nested(test, blocks, -1)))
    return found


def _within(span: tuple[int, int], bounds: list[tuple[int, int]]) -> bool:
    """True when a span sits wholly inside one of the given bounds."""
    return any(start <= span[0] and span[1] <= end for start, end in bounds)


def _expands_outside(run: str, names: tuple[str, ...], spans: list[tuple[int, int]]) -> bool:
    """True when the script expands the secret anywhere but the -z presence test."""
    for name in names:
        if f"secrets.{name}" in run:
            return True
        for match in _expansion(name).finditer(run):
            inside = any(start <= match.start() and match.end() <= end for start, end in spans)
            if not inside:
                return True
    return False


def _guard_problems(step: Step, secret: str) -> list[str]:
    """Every reason this step cannot refuse an empty secret, named separately."""
    if step.uses:
        return ["the guard is an action, so its script cannot be verified"]
    run = step.run or ""
    names = _bound_names(step, secret)
    problems: list[str] = []
    if step.if_ is not None:
        problems.append("the guard carries a step-level if that can skip the refusal")
    branches = _guard_branches(run, names)
    if not branches:
        problems.append("the guard never tests the secret with -z")
        return problems
    top = [item for item in branches if not item[2]]
    if not top:
        problems.append("the guard is nested inside another conditional, so it can be skipped")
        return problems
    visible = _masked(run, quotes=False)
    tests = [test for test, _, _ in top]
    bodies = [body for _, body, _ in top]
    if _EXPANSION.search(visible):
        problems.append("the guard expands a ${{ }} workflow expression, so the secret can leak")
    if _expands_outside(visible, names, tests):
        problems.append("the guard expands the secret outside the -z presence test")
    errors = [match.span() for match in _ERROR_ANNOTATION.finditer(visible)]
    if not any(_within(span, bodies) for span in errors):
        problems.append("the guard refuses without a named ::error:: inside the -z branch")
    exits = [match.span() for match in _EXIT_NONZERO.finditer(visible)]
    if not any(_within(span, bodies) for span in exits):
        problems.append("the guard does not exit non-zero inside the -z branch")
    return problems


def _finding(workflow: Workflow, job: Job, step: Step, detail: str) -> Finding:
    return Finding(
        RuleId.PUBLISH_REQUIRES_TOKEN_SECRET.value,
        workflow.stem,
        job.key,
        step.line,
        f"{workflow.path}:{step.line}: {detail}",
    )


def publish_requires_token_secret(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """Every publish job refuses an empty token secret before it uploads."""
    publish = _publish_step(job)
    if publish is None:
        return
    secret = _secret_from(publish)
    if secret is None:
        # The token-at-publish decision owns a password that is not wired at all.
        return
    index = job.steps.index(publish)
    before = [step for step in job.steps[:index] if _bound_names(step, secret)]
    if not before:
        after = [step for step in job.steps[index + 1 :] if _bound_names(step, secret)]
        where = "after the publish step" if after else "nowhere"
        culprit = after[0] if after else publish
        yield _finding(workflow, job, culprit, f"no empty-token guard for {secret}: the guard is {where}")
        return
    for step in before:
        problems = _guard_problems(step, secret)
        if problems:
            yield _finding(workflow, job, step, "; ".join(problems))


def _publishes(job: Job) -> bool:
    # Only direct publish steps are in scope; a publisher reached through a
    # reusable workflow call has its body in that called workflow, not here.
    return _publish_step(job) is not None


def _restores_cache(step: Step) -> bool:
    uses = step.uses or ""
    if any(marker in uses for marker in _CACHE_ACTIONS):
        return True
    if "astral-sh/setup-uv@" not in uses:
        return False
    if "enable-cache" not in step.with_:
        return True
    value = step.with_["enable-cache"]
    return value is True or (isinstance(value, str) and value.lower() == "true")


def _uploads_artifact(job: Job) -> bool:
    return any(step.uses and "actions/upload-artifact@" in step.uses for step in job.steps)


def _publish_ancestry(workflow: Workflow) -> set[str]:
    """Publishers and every artifact-producing job upstream through needs."""
    publishers = {key for key, item in workflow.jobs.items() if _publishes(item)}
    pending = list(publishers)
    seen: set[str] = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        item = workflow.jobs.get(key)
        # Pure gate jobs restore read-only caches (zizmor allows them) and
        # carry no artifact; only producers can pass a poisoned cache onward.
        if item is not None and (key in publishers or _uploads_artifact(item)):
            pending.extend(item.needs)
    return seen


def publish_no_cache_restore(workflow: Workflow, job: Job) -> Iterator[Finding]:
    """Publish doors and their artifact builders restore no cache."""
    if job.key not in _publish_ancestry(workflow):
        return
    for step in job.steps:
        if _restores_cache(step):
            yield Finding(
                RuleId.PUBLISH_NO_CACHE_RESTORE.value,
                workflow.stem,
                job.key,
                step.line,
                f"{workflow.path}:{step.line}: publish-ancestry job {job.key} "
                f"restores a cache via {step.uses}",
            )
