+++
slug = "index"
quadrant = "explanation"
order = 0
title = "crawlutron documentation"
summary = "Why this site publishes only what a source of truth can produce, and what it holds today."
promises = ["explanation"]
+++

# crawlutron documentation

crawlutron is a policy-driven, self-hosted web crawler: it crawls, waits, refuses,
extracts and reports — and it never bypasses an access control. This site is where
the behaviour, the limits and the failures are written down in one place.

## What this site publishes

Only what a source of truth can produce:

- A **reference page** is rendered by its generator from the live tree or the live
  model, front matter included, and the render is parsed again by the same validator
  that reads a hand-written page. A reference page with neither a generator nor a
  source is a build error: a fact with no source of truth is a future lie.
- An **explanation** page, like this one, states the reasoning once, so a reader does
  not have to reconstruct it from commit history.

Today the registry (`scripts.site.model`) reads `site/`, validates each page and orders it;
`scripts.site.render` turns a page into HTML and `scripts.site.build` emits the site. Nothing
outside `site/` reaches the registry, whatever a document claims about itself.

The published root is `site/`, and it is the only root the registry reads. A document
that lives anywhere else — `docs/` included — is not published, whatever it claims
about itself: the fence is structural, not a list somebody maintains.

That fence is the whole reason a document outside `site/` can say it is `published`
in `docs/retirement-ledger.toml` without being published *here*. That ledger records
a document's audience, so a reader of the repository knows which prose is for people
using crawlutron and which is a process record; the ledger row publishes nothing.

## What this site holds today

One explanation page: this one. The remaining quadrants — tutorials, how-to guides
and reference — are empty, and a page that advertises one of them is refused against
the site it ships with, so this page cannot promise a section that is not there.

## How it is validated

The site root is discovered mechanically, and every page's front matter is validated
before any page is served. A page that names an unknown field, repeats a slug,
collides on its `(quadrant, order)` slot, carries a `date` without `history`, points a
binding at a module that does not import or whose `render` is missing, or declares a
shell listing without `requires_execution` is a build error, not a warning. The
registry refuses, names the file and says what to do instead; nothing is repaired
silently.
