# Overrides and the UI

Decided 2026-12-21, building step 3 of the post-pricer roadmap from the design's UI and overrides tab
(build steps U1 to U4) and the plan written for it. Step 3 comes in five parts, each a pull request
that can be deployed by itself. This note grows with them.

| Part | What it adds | State |
| --- | --- | --- |
| 3.1 | Migration 0025, a visit that gives up, one place that asks for runs, the blend at the best price, shadow runs priced | Built |
| 3.2 | `swish.overrides`, runs asked for when an override is saved, shadow runs made and scored | To come |
| 3.3 | The app, its query module and the Health page | To come |
| 3.4 | The Slate and Game pages | To come |
| 3.5 | The Overrides and Edges pages | To come |

## Which overrides apply

- **`api.overrides_asof(game, cutoff)` is the one rule**, a table macro, as the design has it. The
  scheduler, the overrides component and the UI read it.
- **The feature builder keeps its own statement of it**, A6 and B12 over `known_overrides`. The builder
  reads everything through views that hold it to its cutoff, and the leak check rests on that, so it
  can't read a macro that takes a cutoff of its own. `tests/overrides/test_asof_parity.py` puts the same
  rows before both, some made by hand for each rule and 300 made at random, at a dozen cutoffs, and
  asks for the same rows, values and overtaken marks.
- **A value out of range is passed over before the winner is picked.** A6 and B12 filter first, so an
  earlier entry in range stands. Filtering after would have dropped the player.
- **The scheduler's own statement was a third rule, and a wrong one.** `OVERRIDES_IN_FORCE` counted
  every entry and not the one that stands, took one that ended before the tip, and took notes. Part 3.2
  has it read the macro.
- **Only a note may be for a whole team**, and it is given for the two teams that play.
- **`affects_model` is false for a note.** Saving a note must never cause a run.
- **It isn't in the data dictionary**, whose test lists tables and views and would refuse an entry with
  no table behind it. Its columns are described in `src/swish/overrides/README.md`.

## The types that can be entered

- **Availability, minutes cap, minutes target and note.** Nothing in the models reads `starter` or
  `usage_shift` yet. The table, the codes and the macro know them, and the form will show them switched
  off, so that no one can enter an override that does nothing.
- **They wait for step 4 because wiring one in changes the feature set's ID.** That would leave the
  week's kept fits unused and mark runs stale in the middle of the live test.

## The blend at the best price

- **`best_blend_prob` is the number the flag is decided on**: `blend_at` of the model's chance at the
  best price's line. `blend_prob` is the blend at the market's line, which is another number where the
  best price is at another line. The UI shows what is stored and works nothing out, so it had no way to
  show why a bet was flagged.
- **`blend_ev = (1 - push share) * (best_blend_prob * price - 1)`.** The blend is a chance given no push,
  and a push gives the stake back. It is zero exactly at the price's break-even, and with all the weight
  on the model it is the stored `ev`.
- **`ev` stays as it was**, the model's own. On a flagged prop it is far larger than the blend's, since
  most of the weight is on the market. Bets are to be ordered by `blend_ev`.
- **Older rows have neither.** They aren't filled in: a run is priced again only against new odds, and
  a row says what was known when it was priced.

## The views for the pages

- **`api.latest_edges` and `api.latest_runs` keep their rows.** The pricer and the scoring read them.
  They leave out games that have tipped, past dates and runs that failed their checks, all of which a
  page has to show, so the pages have three views of their own.
- **`api.slate_games`**: a row per game, run or no run. The newest run is named apart from the newest
  that passed its checks, so that a page can say a run failed and still show the one before it.
- **Its counts of news are as of now, or as of just before the tip** for a game that has tipped. The
  overrides are counted by the macro itself.
- **`api.run_edges`** has every edge of every run with its words. It doesn't say which snapshot is the
  newest: with a window over the table to work that out, a day's edges took 19 seconds on 28 million
  made-up rows, and 0.5 seconds without. The query for a page picks the newest among the rows it asked
  for.
- **`api.snapshot_quotes`** has every book's price in every snapshot.
- On the same made-up data, 11,000 games and 3 million injury rows, a day's slate took 45 ms.

## A visit that gives up

- **`visit(paths, timeout=5.0)`** raises `DatabaseBusyError` if its turn hasn't come in time, and names
  the program that has the database. The design has a page wait up to 5 seconds and then show what it
  last had, and `flock` waits for ever.
- **A job gives no timeout and waits as it always has.**
- **The wait covers threads too.** Streamlit runs each reader in a thread of one program, and the door
  has a lock for threads in front of the one for programs.
- **A visit that gave up is written down** in `logs/<day>/database.jsonl` with the other long waits, with
  no time held.

## One place that asks for a run

- **`swish.db.run_queue` adds the rows of ops.run_requests**, for the scheduler, the overrides and the
  UI. The three may not import one another, and all of them import `swish.db`. What happens to a request
  once it is there is still in `swish.scheduler.queue`, whose names haven't changed.
- **`add_news` joins the caller's transaction**, so an override and the runs it asks for are saved
  together or not at all.
- **The heartbeat reader and `american_of` moved to `swish.common`** for the same reason. The import
  rules in `pyproject.toml` are as they were.

## Shadow runs, priced

- **A shadow run is the scored run made again without its overrides**, with the same seed and with
  `base_run_id` naming the scored run. Part 3.2 makes them. This part prices them.
- **It is priced against the snapshots that decide its scored run's flags, and no others.** The pull
  that decides a morning or afternoon run's flags is made 15 minutes after the run, and
  `swish pricer update` found runs through `api.latest_runs`, which has live runs alone, so a shadow run
  would never have been priced.
- **A pre-tip shadow run is looked for too**, which the plan didn't ask for. Its odds are nearly always
  read before it is made. When they are late the scored run, being the newest, is priced against them a
  minute later, and without this its shadow would have had nothing to be compared by.

## My sportsbooks

- **`[ui] my_books` in the outside settings file**, since where a person has accounts is their own.
  Unset, the UI starts with DraftKings and FanDuel. An empty list means every bettable book.
