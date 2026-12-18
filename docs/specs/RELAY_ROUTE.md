# Relay route: agents can run on RelayAI as well as OpenRouter

Status: approved by the owner on 2026-12-17 ("I'd like you to build it"). One phase, one PR.

## Why

OpenRouter refused every wake from 14:38 on 2026-12-17 (`http_rejected`), and the owner has no
OpenRouter credit to spend. The owner already pays for RelayAI (`https://ru.cheapvibecode.ru/v1`), the
relay their Pi and OpenCode use. It is OpenAI-compatible and offers about 50 models. This lets the owner
put any agent on a relay model from Settings, and switch it back to OpenRouter later.

## What the owner does

1. Settings: paste the RelayAI key once (write-only, like the other keys).
2. Settings: for an agent, choose a model that starts with `relayai/`, for example `relayai/gpt-6-luna`.
   The relay models are listed beside the OpenRouter catalog.
3. The heartbeat already opens a new same-day segment when the chosen models change, so the switch
   takes effect at the next wake. A segment keeps the models it opened with, as today.

## How it works

- **One model name says the route.** `relayai/<model>` goes to the relay; every other name goes to
  OpenRouter as today. The run's manifest freezes the names, so old runs read the same and an agent goes
  back to OpenRouter by choosing an OpenRouter model again.
- **One doorway.** The existing transport (`provider.py`) picks the address and key from the model name.
  Same reservation, request record, request limits, witness and failure codes. No fallback: if the relay
  refuses, that request fails, as an OpenRouter refusal does. The relay request sends
  `max_completion_tokens`, no OpenRouter routing fields, and the bare model name; the returned model must
  match it.
  The request is a fixed address, a Bearer header with the relay key only (never the OpenRouter key, and
  no fallback between keys), no redirects, and the same sanitized failure codes. A returned model name
  must equal the bare name when present (OpenRouter's existing rule); the first live request checks this.
- **Relay models in the catalog.** The relay has no public catalog with limits, so a small table in code
  (`core/runtime/rehearsal/relay.py`) lists each relay model's context and output limits, copied from the
  relay's own client setup (Pi's `models.json`). At prepare, selected relay models join the frozen catalog
  snapshot as ordinary rows with prices `"0"`. A stored run is validated from its frozen rows, never
  against the table, so dropping a model later never breaks an old run. The OpenRouter catalog GET is
  skipped when no agent uses an OpenRouter model. The snapshot's `source` stays `"openrouter"`, so stored
  manifests and the store's own checks are unchanged.
- **Money.** The relay bills a prepaid allowance in its own units (roubles, with model tariffs and a
  possible ×5 multiplier), and gives no USD price. So a relay request's dollar cost is recorded as
  **unknown**, never guessed, and its set-aside is $0: relay requests do not count against the daily
  dollar budget. Any `usage.cost` the relay returns is dropped on every outcome, including errors, before
  it reaches the record. The owner watches the allowance on the relay's own dashboard (owner's decision,
  2026-12-17: "not worried"). The request count limits per day (`max_requests`, wakes per agent) still
  apply to every route.
- **The budget gates stay as they are.** The heartbeat stops wakes when the day's counted dollars reach the
  daily budget. Relay requests count $0, so they never use the budget up; only OpenRouter charges can.
  Making the gate per route is left out on purpose: the owner sets the budget well above OpenRouter's
  spend (free models count $0 too), and one gate is easier to understand.
- **Connection check.** The Settings check never sends a relay model to OpenRouter. A `relayai/` model
  shows as a relay model: listed in the table or not, and whether a relay key is set. With no relay key the
  row fails, so the check never says "everything answered" when no one could wake. The data-key checks
  gain one free row: `GET /v1/models` with the relay key, which says if the key works without spending.
- **Keys.** A new write-only Settings slot `relayai` in the existing `SECRET_SLOTS` storage. The heartbeat
  reads it only to send relay requests. Like the other keys, Settings shows only whether it is set and its
  last four characters; the key itself never reaches the browser, logs, run data or error text. Saving it
  starts nothing.
- **Each route needs its own key.** Before a live tick, the heartbeat checks that every route today's chosen
  models use has its key; with no model chosen yet, either key is enough. If a key goes missing mid-day, a
  wake on that route fails before anything is reserved or sent, with `route_key_missing`, and the other
  agents carry on. The rehearsal command line reads `REHEARSAL_RELAYAI_API_KEY` beside
  `REHEARSAL_OPENROUTER_API_KEY` and applies the same rule to the frozen run's models.

## Tests (offline)

- A `relayai/` model is sent to the relay address with the relay key, the bare model name,
  `max_completion_tokens`, and no `provider` field; an OpenRouter model is unchanged.
- A relay reply's `usage.cost` is not recorded as USD; the request counts $0 and its cost is unknown.
- A missing relay key fails that wake with `route_key_missing`, nothing reserved; OpenRouter agents still run.
- The manifest accepts a mixed snapshot (OpenRouter rows plus relay rows from the table); an unknown
  `relayai/` model fails `selected_model_absent`.
- Settings stores and masks the `relayai` key like the other write-only keys; neither key appears in a
  request record, failure code or check result.
- A relay-only prepare makes no OpenRouter catalog request; a mixed one freezes both kinds of row.
- The connection check reports a relay model without calling OpenRouter, and fails it with no relay key.
- A live tick refuses OpenRouter models when only the relay key is set, and starts relay models with it.
- The rehearsal command line hands the relay key to the transport and refuses a relay run without it.
- The dashboard's model list offers the relay models, and its Settings client accepts the relay check row.

## Not in this phase

The relay's balance on the Heartbeat page (it has no documented balance API), reasoning-effort settings,
and Codex's offline format check in `spec/relayai`.
