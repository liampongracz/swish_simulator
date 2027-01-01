# What-if runs

Decided 2026-12-30, from Liam's plan for step 5 of the post-pricer roadmap. This is its third part (5C, UI
step U5). On the Game page a change can be tried on a run before it is saved: a player ruled out, a cap or a
target on his minutes, or a place in the five. The run lane makes the run again with the change, and the
page shows the two side by side. The code is in `swish.overrides.store`, `swish.db.run_queue`,
`swish.scheduler.projection_runs`, `swish.ui.comparison` and `swish/ui/views/what_if.py`.

## What is tried

- **The changes are drafts in `model.overrides`.** `ask_what_if` saves them and adds the request in one
  transaction, by the same rules as an override of the game, so what is tried can always be saved. A draft
  is never in force: `api.overrides_asof` and the feature builder's `known_overrides` leave drafts out, and
  only a reader opened with their IDs is given them.
- **The run on screen is what is changed.** It has to be a live run that passed its checks. On a what-if
  run's own page it is the run that one was compared with.
- **Same cutoff, same seed, same stage.** The run is made on what the base run knew, with the overrides that
  were in force at its cutoff. A draft stands in place of a saved override of the same player and type. What
  came in after the cutoff isn't there, an override saved since included, and the page says how old the base
  run is. The random numbers are the base run's too, so the difference is the change and not the luck of the
  draw.
- **Only the user's own features are built again.** The base run's features are read from its cached context,
  or built once more at its cutoff where that is gone, and A6 and B12 are built anew with the drafts. No
  other feature reads an override (`OVERRIDE_FEATURES`), so nothing else can differ.
- **It is priced against the odds its base run was priced against**, by the rule the pricer already had.
- **It says what else sets it apart.** Where the code, the features or the week's fits aren't those the base
  run was made with, the run is marked, since part of the difference then isn't the change.

## How it is run

- **In the run lane, like every run.** The page can't start one: the run queue has one runner, and cron
  starts it every minute. A what-if request goes first. It waits for no other run of its game, and a job
  that stands by for a cutoff wakes for one.
- **Changes that are saved or dropped while the run is made ready are not played** (after review). It is
  looked at when the request is taken and again once its features are built, which takes seconds.
- **A first look, then the whole run.** The first block of games (2,000) is played, kept and priced as a run
  of its own, marked `preliminary` in its checks, and the request points to it while it goes on running.
  Then all the games are played and the request points to that run. Its first block is the first look's
  games again. Playing them twice costs a fifth more time and keeps a run one thing: a folder, a row and its
  prices, written once.
- **A first look that breaks is passed over.** The whole run is played all the same and says what is wrong.
- **A first look stays where the whole run never came.** The page says that the full run didn't finish, above
  the first look's figures. A run that failed its checks, or whose prices failed theirs, is compared with
  nothing.
- **It never has a shadow run and is never a projection.** `api.latest_runs`, the Slate, the Edges page,
  live scoring and the audit read live runs alone.
- **Nobody is told of one that fails.** The person who asked sees it on the page, so the watch job leaves it
  out as the health summary does.

`tests/scheduler/test_what_if_runs.py` plays one with the real simulator and holds it to the same games as a
direct simulation with the change, and its first look to the first block of them.

## On the page

- **It waits by looking every 2 seconds**, in a visit of its own that reads one row. After 30 seconds the
  page says why it still waits: the run lane is busy and with what, paused, or stopped. The request stays in
  the queue whatever the page does.
- **What moved, the largest first.** The spread, the total and the home team's chance to win. The fair lines
  go by half points, so how far the average margin and total moved is said beside them. Then the players, by
  how far their minutes moved over all the games, and the bets whose status is another at the same odds.
- **Saving is saying it for real.** The page asks for the reason and the source then, since a draft has
  neither worth keeping. Each draft is saved as a new override that starts at that moment, in place of the
  one there was, and one news run is asked for. The drafts are withdrawn, and so they are when dropped.
  What there is to know of each is said, as things stand once all of them are saved.
- **Several can be kept** and are listed beside each other until each is saved or dropped. The runs stay in
  the run picker for a week, when the tidy step deletes them with the old drafts.
- **A game that has tipped has no such section**, since nothing can be saved for it any more.

There is no migration: `ops.run_requests` has had `override_ids` and `base_run_id` since the run queue was
made.
