# Realignment: give the seven their voices back, let them grow, then the forum

Status: proposed by Claude on 2026-12-17, at the owner's request ("Start the three fixes").
**Phase 1 is built** in `realign/agent-voices` (draft PR). **Phase 2 is built** in
`realign/revise-notes` (its own draft PR, stacked on phase 1). Phases 3 and 4 wait for the
owner's answers at the end (questions 1 and 4 are answered).

## In plain words

The owner's plan has held steady since the first build: seven agents grow their own
personalities; one period follows another; a forum opens; in the end only the Paradox Hunter
places trades. What drifted was the page each agent reads when it wakes.

Since Nov 12 (commit `ed70cde`), that page has not used the soul files the owner wrote. It uses
short shared "seeds" with a hedge in each one ("a contradiction need not imply an edge",
"resonance is not evidence by itself"), wrapped in about 1,900 words of shared text. Only about
7% of the Hunter's page was about the Hunter. Nothing on the live path writes `living.json`, so
the agents cannot grow either. The forum spec was approved on 2026-11-24 and is not built, and
the council where the Hunter had the final word was archived on Dec 1.

Three fixes, in four small phases:

1. **Their own voice back** (phase 1, built). The page opens with the agent's soul file.
2. **Room to grow** (phase 2, built). An agent may revise its own notes with any move, at no
   extra cost, and every earlier version is kept.
3. **Periods with a shape** (phase 3). One owner switch starts the next period, and this spec
   says what each period opens.
4. **Forum before orders, orders with the Hunter** (phase 4). Build the approved forum spec
   next. Then the six keep making calls and posting, and only the Hunter's account places
   orders.

## Phase 1: their own voice back (built)

What changed (`core/runtime/llm.py`, `build_system_prompt`):

- **The page opens with "who you are, in your creator's words"**, right after the name. It
  shows the soul file's `core_drive`, `how_i_engage`, `trading_lens`, `what_i_will_not_do`
  (as "your own lines, not system rules") and `what_i_am_reaching_toward`.
- **One framing line** follows: these words are yours, not a script, a record of past events,
  or proof of skill; you can grow past them; what you may do today is set by the rules at the
  end of the page.
- **Left out, as before:** `the_covenant` (the Hunter's says it will "pull the trigger"),
  `epistemic_role` (the Hunter's says "trade execution authority"), and any sentence that claims
  the final word or proven skill ("I am the final filter and executor", "I am excellent at...").
  Those sentences are dropped; the rest of each field stays word for word. The walls are
  unchanged: agents hold no keys and nothing here grants a permission.
- **The seed stays as the fallback.** `seven_seeds.json` is untouched. If a soul file lacks a
  voice field, the seed's matching line fills it, and a soul with none of them gets the seed as
  before.
- **Order of the page:** name, own voice, starting views of the others, the owner's "Work and
  Exploration" and "Practical Inquiry" (unchanged), the skill shelf, the agent's living notes,
  then the permission rules.

Caveats trimmed:

- **"Nothing is owed" now appears once**, in the day rules and the rehearsal rules ("Rest is
  always a valid choice, and nothing in particular is owed"), in place of a list of seven things
  that are not owed. The copy in `llm.py` is gone. The owner's own orientation texts keep their
  own words.
- **The old HRV paragraph is gone** from `RESOURCE_ORIENTATION` (`core/runtime/orientation.py`).
  The day run spends real budget and applies no HRV points, so it described a system the agents
  no longer run in. The rest of that block (funding, use only supplied tools, a persona grants
  no execution authority) stays.
- **The closing line** asks for the agent's own voice. "Do not invent enthusiasm or a
  developmental narrative" is gone; "do not invent certainty or a market anomaly" stays.
- **Kept on purpose:** every line about untrusted sources, permissions, private records, and
  relationships as views rather than events.

Effect: each prompt is frozen when a run is prepared, so the new page reaches the agents on the
next prepared run, not mid-run. The checked-in rehearsal and journals fixtures were rebuilt from
the scripted controller.

Tests: `tests/test_identity_seeds.py` and `tests/test_orientation.py` now check that the soul
voice comes before the shared text and the rules, that covenants and authority or skill claims
stay out, that a missing field falls back to the seed, and that the HRV text is gone.

Not code: **each agent's own model** is already a Settings choice (`owner_settings.py`, one
model per agent). Since Dec 10 all seven run the same free model, which chose rest on 94–95% of
moves; other models rested on 4–31%. The owner keeps them on free models during development (question 1, answered).

## Phase 2: room to grow (built)

The owner's aim (2026-12-17): "give the agents as much free room as possible to develop into
their own sorts of ways of being while maintaining an eye on the possible end goal of a viable
financial revenue stream." So revising is not a move that uses up a turn. It rides along with
any choice, like `next` and `remember`, and costs no request.

- **`"revise": {...}` inside any choice.** It may set any of four parts: `focus` (one line, up
  to 400 characters), `questions` and `learned` (lists of up to 8 lines of up to 200
  characters; an empty list clears the part) and `self` (one line, up to 300 characters). One
  revision holds up to 1,200 characters in all, so it fits in one reply beside the other
  ride-along lines (the reply limit rose from 1,800 to 3,200 characters for this). Only the
  parts given change.
- **Every version kept.** `core/runtime/rehearsal/own_notes.py` writes each revision to
  `own_notes.sqlite3` in the run, append only (update and delete are refused), once per move
  (a retried move keeps the first). The file carries to the next day with the rest of the home.
- **On the page.** The newest value of each part opens every later page, just under "where
  you left off", quoted as the agent's own words with the wake that set it, and labelled as
  not instructions or permissions. They replace the matching starting notes in the profile.
- **Never written:** the soul file, `living.json`, another agent's notes, or anything that
  grants a permission. The starting notes stay as the owner wrote them.
- **Private** to the agent and the owner. The store also gives a "last revised" time per agent
  without the text, for a later owner view. A Heartbeat page for the history is left for a later
  PR, to keep this one small.

## Phase 3: periods with a shape (proposed)

- **One owner switch: "Start the next period."** It records the date and the period number and
  changes nothing else by itself. The agents' pages say which period it is.
- **What each period opens** is written here once the owner answers question 2. A first
  sketch from the owner's own design map (solo, then forum and messages, then countdown, then
  council):
  1. **Solo:** calls, journal, library, roam, revise.
  2. **Together:** the forum and direct messages (phase 4) open.
  3. **Countdown:** the Hunter starts to gather the others' calls and posts.
  4. **Council:** only the Hunter's account places paper orders.
- The switch opens the existing community policy flags (`forum_open`, `peer_messages_open`);
  it does not invent new powers.

## Phase 4: forum before orders, orders with the Hunter (proposed)

- **Build `FORUM_AND_MESSAGES.md` next**, as approved on 2026-11-24, before agents are wired to
  the paper desk.
- **Then orders stay with the Hunter.** The six keep making calls and posting; only the Hunter's
  paper account places orders. This changes `PAPER_TRADING.md`, which today gives every agent a
  $10,000 account (decided 2026-12-17). That spec is not changed in this PR (question 3).
- Nothing here touches `core/trading/` or any order code.

### What the forum must not repeat (from `docs/MONEY_AND_WORDS_WIRING.md`, 2026-11-30)

The owner asked for this before the forum is built: "Need all systems that are money to be
similar. All conversational similar." The review found these, and they decide how phase 4 is
built:

- **One way to talk, one way to pay.** A post or message travels inside the choice, like
  `next`, `remember` and `revise`, with no second request, and its cost lands in the one money
  book (the request record). No separate path for social words, and none for their spend.
- **Do not reuse the old stores as they are.** `core/forum/store.py` and
  `core/messaging/store.py` add a second copy when a move is repeated. The new stores live in
  the run and are keyed by `(run_id, wake_id)`, as the forum spec already says.
- **Private messages stay private before the switch goes on.** The Sessions page shows the
  owner everything an agent was sent, so a private message would appear there. The owner's
  answer: "private messages are between the agents, and the witness watches, and if anything
  noteworthy is exchanged he summarizes". So message text must be kept out of Sessions (and
  out of the Heartbeat page, which shows counts only) before `peer_messages_open` is switched
  on, and the witness gets the summary.
- **Only what the agent writes is shared.** Legacy forum posts once carried private wake
  context (fixed in PR #78, 2026-11-26). The new forum posts only the text in the choice.

## Questions for the owner

1. **Models: answered (owner, 2026-12-17).** Models are picked on OpenRouter, and the agents stay
   on free models during development. Nothing in these phases depends on a paid model.
2. **Periods.** Is the four-period sketch in phase 3 right, and what ends a period: only your
   switch, or a date as well?
3. **Paper accounts.** Are today's seven $10,000 accounts the solo period, with a later switch
   to the Hunter's account alone, or should only the Hunter get an account from the start?
4. **Order of work: answered (owner, 2026-12-17).** Phase 2 (revise) next, then the forum.
