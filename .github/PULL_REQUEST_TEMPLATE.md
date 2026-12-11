## What and why

<!-- What changes, and the motivation. -->

## Related issues

<!-- Cite every issue this touches, each with a plain-language description:
     Closes #12 (a page loaded under an old filter paints stale rows) -->

## Tests run

<!-- Paste the commands you ran and their summary lines, e.g.
     ./scripts/run-tests.sh -q   ->  <N> passed (copy the summary line; N moves)
     A default run deselects the browser, slow and real_pbkdf2 markers; say so
     if you did not run the full suite. -->

## Checklist

- [ ] The change has tests, and every new or changed line is covered by them.
- [ ] Every commit message cites its issue by number (`#12` inside a Conventional Commit subject, e.g. `fix(api): ... (#12)`).
- [ ] No `# noqa`, `# type: ignore`, or other inline suppressor was added.
- [ ] Security-sensitive code touched? Call it out above and link the relevant
      section of `docs/reviews/ADVERSARIAL_REVIEW_BROWSER_CRAWLER.md`.
- [ ] Docs that this change makes stale were updated in the same PR.
