#!/usr/bin/env bash
# Structural architectural-review check for one GitHub issue: PASS needs a review
# heading with Reach, Design and Walk-past as headings, never prose mentions.
# Usage: scripts/ticket_arch_review.sh <issue-number>
set -euo pipefail
cd "$(dirname "$0")/.."

n="${1:?usage: ticket_arch_review.sh <issue-number>}"
# Reviews are recorded as comments (the issue body is set once at creation), so
# the scan reads the body and every comment: the gate must agree with the record.
body=$(gh issue view "$n" --json body,comments \
  -q '.body + "\n" + ([.comments[].body] | join("\n"))' 2>/dev/null) || {
  echo "FAIL: issue #$n not found"
  exit 1
}

# A verdict token, not a bare exit code: NOHEADING and MISSING are the two red
# faces, OK is the only pass, and an unexpected word crashes into the catch-all.
verdict=$(printf '%s\n' "$body" | awk '
function level_of(text,   marks) {
  if (!match(text, /^#+[ \t]/)) return 0
  marks = substr(text, 1, RLENGTH)
  gsub(/[^#]/, "", marks)
  return length(marks)
}
BEGIN { infence = 0; inarch = 0; arch = 0; reach = 0; design = 0; walk = 0 }
{
  if ($0 ~ /^[ \t]*(```|~~~)/) { infence = !infence; next }
  if (infence) next
  lvl = level_of($0)
  if (!inarch) {
    if (lvl > 0 && tolower($0) ~ /^#+[ \t]+architecture[ \t]+review([ \t]|$)/) { inarch = 1; arch = lvl }
    next
  }
  if (lvl > 0 && lvl <= arch) exit
  text = tolower($0)
  if (lvl >= 2 && text ~ /^#+[ \t]+reach([ \t]|$)/) reach = 1
  if (lvl >= 2 && text ~ /^#+[ \t]+design([ \t]|$)/) design = 1
  if (lvl >= 2 && text ~ /^#+[ \t]+walk[- ]?past([ \t]|$)/) walk = 1
}
END {
  if (!inarch) { print "NOHEADING"; exit }
  missing = ""
  if (!reach) missing = missing (missing == "" ? "" : ", ") "Reach"
  if (!design) missing = missing (missing == "" ? "" : ", ") "Design"
  if (!walk) missing = missing (missing == "" ? "" : ", ") "Walk-past"
  if (missing != "") { print "MISSING: " missing; exit }
  print "OK"
}') || {
  echo "FAIL: #$n architectural-review check could not run"
  exit 1
}

case "$verdict" in
  OK)
    echo "PASS: #$n carries an architectural review (## Architecture review with Reach, Design, Walk-past)"
    ;;
  NOHEADING)
    echo "FAIL: #$n has no '## Architecture review' heading (prose mentions do not count)"
    exit 1
    ;;
  MISSING:*)
    echo "FAIL: #$n architecture review is missing required headings: ${verdict#MISSING: }"
    exit 1
    ;;
  *)
    echo "FAIL: #$n architectural-review check produced no verdict"
    exit 1
    ;;
esac
