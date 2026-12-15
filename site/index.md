+++
slug = "index"
quadrant = "explanation"
order = 0
title = "crawlutron documentation"
summary = "Why this site publishes only what a source of truth can produce, and where each kind of page lives."
+++

# crawlutron documentation

crawlutron is a policy-driven, self-hosted web crawler: it crawls, waits, refuses,
extracts and reports — and it never bypasses an access control. This site is where
the behaviour, the limits and the failures are written down in one place.

## What this site publishes

Only what a source of truth can produce.

- A **reference page** is rendered by a generator from the live tree or the live
  model: the property inventory, the test-harness map, the gate roster. If the
  generator cannot produce the page, the page is not published.
- A **guide** is authored, and the commands it shows are executed on the tree
  before a reader sees them.
- An **explanation** page like this one states the reasoning once, so a reader does
  not have to reconstruct it from commit history.

The published root is `site/`, and it is the only root the build reads. A document
that lives anywhere else is not published, whatever it claims about itself: the
fence is structural, not a list somebody maintains.

## How it is built

The site root is discovered mechanically and every page's front matter is validated
before a byte of HTML is produced. A page that names an unknown field, repeats a
slug, collides on its quadrant order, carries a `date` without `history`, or points
a binding at a module that does not import is a build error, not a warning. The
registry refuses; nothing is repaired silently.

## Where to go next

- New here: read the tutorial, then the how-to for the thing you are trying to do.
- Looking for a fact: use the reference pages; every table there is generated.
- Looking for the why: use the explanation pages and the design notes.
