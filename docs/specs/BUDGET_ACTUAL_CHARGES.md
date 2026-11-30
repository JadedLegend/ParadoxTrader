# Budget counts actual charges, not worst cases

Status: approved 2026-11-21 (step 1 of `docs/REVIEW_2026-11-20.md`). One phase.
Revised 2026-11-30 at the owner's request; see "What changed" below.

## The problem

Before every request, the guard sets aside the most it could cost: every input byte
priced as a token, plus the full output allowance. That set-aside was never given
back. On Nov 20 the guard had set aside $2.99 of the $3.00 budget by 1:30 PM Eastern
and stopped every later wake, while OpenRouter had actually charged $0.42.

## The rule

Each request counts against the budget as:

| The request | Counts |
|---|---|
| Finished, and the provider **reported** its charge, whether or not the reply was usable | that reported charge |
| Refused outright (HTTP 3xx or 4xx, except a 408 time-out), or never sent, with no charge reported | nothing |
| In flight, uncertain, a server failure (5xx) or 408, or a reply whose charge is unknown or only estimated | its full set-aside |

A request is set aside in full before it's sent, so the guard can never admit more than
the budget allows, even with several requests in flight. A reported charge above its
set-aside counts at the higher, reported figure.

**The budget is the owner's budget now**, not the one frozen when the day opened: the store
reads it each time money is set aside, so lowering it stops the next request, even inside
an open wake. Raising it still opens a new segment at the next wake.

## What changed (2026-11-30)

- Failed replies used to keep their full set-aside. Checked against the owner's key: since
  it was saved (Nov 22), the app's recorded charges came to $7.5034 and OpenRouter showed
  $7.50 spent. The 49 requests with no reported price therefore cost about nothing, while
  they and the failed replies held $1.27 of budget between them. Every HTTP refusal on record
  was a 429 (56) or a 404 (4).
- The API left `counted_usd` out, so the pages showed the raw set-asides as if they were
  spending ($13.26 for a run that cost $2.32). It is now included, and the pages show
  what was spent, with any hold on its own line.

## Where it applies

One helper in the store decides what each request counts, and every budget decision
uses it:

- admitting a request (`reserve_request`)
- the run summary (new `counted_usd`; `reserved_usd` stays as the raw history)
- the heartbeat's "today's budget is spent" check, and the budget a new segment of
  the day gets
- the remaining budget the agents are told about in their choice
- the Heartbeat page: the "Set aside" tile becomes "Counted against the budget"
  (actual charges plus holds still waiting to be charged). "Spent today" stays.

## Tests

- A reported charge replaces the set-aside, and a later request is admitted that
  would have been refused before.
- A failed reply counts only its reported charge; a refused or never-sent request with no
  charge counts nothing.
- In flight, uncertain, server-failure, unknown-cost and estimated-cost requests all count in full.
- Lowering the budget stops the next request in a day that is already open.
- The budget still refuses a request that would pass it.
- The heartbeat keeps waking after the old set-aside total would have stopped it.
