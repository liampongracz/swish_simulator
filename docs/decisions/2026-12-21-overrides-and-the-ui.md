# Overrides and the UI

Decided 2026-12-21, building step 3 of the post-pricer roadmap from the design's UI and overrides tab
(build steps U1 to U4) and the plan written for it. Step 3 comes in five parts, each a pull request
that can be deployed by itself. This note grows with them.

| Part | What it adds | State |
| --- | --- | --- |
| 3.1 | Migration 0025, a visit that gives up, one place that asks for runs, the blend at the best price, shadow runs priced | Built |
| 3.2 | `swish.overrides`, runs asked for when an override is saved, shadow runs made and scored | Built |
| 3.3 | The app, its query module and the Health page | Built |
| 3.4 | The Slate and Game pages | Built |
| 3.5 | The Overrides and Edges pages | Built |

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
  every entry and not the one that stands, took one that ended before the tip, and took notes. It is
  gone, and `projection_runs` reads the macro.
- **Only a note may be for a whole team**, and it is given for the two teams that play.
- **`affects_model` is false for a note.** Saving a note must never cause a run.
- **It isn't in the data dictionary**, whose test lists tables and views and would refuse an entry with
  no table behind it. Its columns are described in `src/swish/overrides/README.md`.

## The types that can be entered

- **Availability, minutes cap, minutes target and note.** Nothing in the models reads `starter` or
  `usage_shift` yet. The table, the codes and the macro know them, and the form shows them switched
  off, so that no one can enter an override that does nothing.
- **The rule is in `swish.overrides`, and not in the form alone.** `save_override` refuses the two, and
  the run lane passes over one put in the table by hand: it is in no run's record and makes no shadow,
  though the macro would list it.
- **They wait for step 4 because wiring one in changes the feature set's ID.** That would leave the
  week's kept fits unused and mark runs stale in the middle of the live test.
- **Since part 4.5 of step 4 the starter override is read too**, and `usage_shift` is the one still switched
  off: see [The starter override](2026-12-22-the-starter-override.md).

## Saving and withdrawing

- **`swish.overrides` has the rules and the two writes**: `save_override` and `withdraw_override`, each
  in one transaction on a connection the page opened, so the page decides how long to wait.
- **The entry time is the page's clock, read when the row is saved.** `OverrideInput` has no field for
  it, so the form can't send one.
- **An entry for one game ends at its tip and takes no other end.** One with no game needs a date, at
  most 30 days away. A game with no tip time yet takes none of its own, since it would have no end.
- **A new entry withdraws the old one of the same player, game and type.** The old row gets the time and
  nothing else in it changes. An entry until a date and one for a game stand side by side, and the one
  for the game outranks the other.
- **A player has to be on a roster now.** The macro gives nothing for a player on neither roster, so an
  entry for one would look saved and do nothing.
- **A run is asked for at once for each covered game that tips within `news_days`**, 2 as for all news. A
  game further away has the override by its first scored run. A note asks for none.
- **Warnings stop nothing.** The plan's three: it replaced an older entry, a target is above the same
  player's cap, and a team's targets come to more than 240 minutes. One more: an entry until a date is
  told of a game where an entry for that game outranks it.
- **"Now in the report" is said of a chance of 0 or 1 alone**, where the newest report has the player out
  or available. The report gives no chance in between, and says nothing of minutes.
- **The newest report is the last one that lists any game of that day**, as the feature builder has it. A
  report leaves out a game with nobody to list. The review of part 3.2 found that the mark went by the
  last report to list the game itself, so it would have stayed on after the player was taken off.
- **An override that covers no coming game is still listed**, last, so that it can be seen and withdrawn.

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
  `base_run_id` naming the scored run. Part 3.1 prices them and part 3.2 makes them.
- **It is priced against the snapshots that decide its scored run's flags, and no others.** The pull
  that decides a morning or afternoon run's flags is made 15 minutes after the run, and
  `swish pricer update` found runs through `api.latest_runs`, which has live runs alone, so a shadow run
  would never have been priced.
- **A pre-tip shadow run is looked for too**, which the plan didn't ask for. Its odds are nearly always
  read before it is made. When they are late the scored run, being the newest, is priced against them a
  minute later, and without this its shadow would have had nothing to be compared by.
- **So is a pre-tip run that a news run overtook** in the minute its odds were late. The review of part
  3.1 found that its shadow would have been priced there and the run itself not. The pull has to be the
  one made for its cutoff, since a pre-tip run takes no stand-in.
- **A shadow run is priced only while the run it repeats is the newest of its cutoff**, also from that
  review. A scored run made again by hand would have left the old one's shadow being priced, with
  nothing to be scored beside.

## Shadow runs, made

- **The features aren't built again.** `Context.without_overrides` drops the values of A6 and B12, which
  no other feature reads: a test holds that. It keeps the feature set's ID and tables. Dropping the two
  from the registry would have made another feature set, with none of the week's kept fits.
- **It is the run there would have been.** With the simulator itself, a game's shadow run came out the
  same, draw for draw, as a run of the game with nothing entered.
- **After the scored run is priced, and before its request is closed.** The scored run's prices don't
  wait for it. A lane stopped in between takes the request up again and makes both.
- **A shadow run that can't be made fails nothing.** The request is done, and its message and the job's
  log say why there is none.
- **Only a scored run has one, and only for an override that changes the run.** A run's record lists
  those overrides alone, so saving a note doesn't make a game be run again.
- **One the lineups file has overtaken isn't among them.** That is the common evening: a player is ruled
  out by hand and by the pre-tip run his team's own list has him out. The features leave the override out,
  so the shadow would be the same run made twice. The review of part 3.2 found that it was being made.
- **It costs a second simulation** at each scored time of a game with an override, and its folder is
  kept as the scored run's is.

## With and without, scored

- **The two are scored each morning** by `swish backtest live`, under `overrides=with` and
  `overrides=without`: the flagged bets' closing line value and profit, over everything, by group and by
  cutoff, and the absolute and signed miss of the projections, by statistic.
- **Only the players an override is about are scored, and the game's margin and total**, as the design
  says. Teammates' projections move too, and what that is worth shows in the bets.
- **What a run expects of a player is his mean if he plays times his chance of playing**, against 0 if he
  didn't. The usual scores take the mean if he plays, of those who did. By that measure the commonest
  override, a player ruled out, would never be scored.
- **Bets are compared where both runs were priced.** An override the lineups file had overtaken did
  nothing in either run and isn't scored. A run with no other override has no pair, or its bets would be
  counted on both sides as if one had been tried. A run with inputs out of date has its pair left out.
- **Each day keeps two more files** beside its bets and projections: `shadow_bets`, and `overrides`, a
  row for each override and statistic with its type and source, for the scores by type and source that
  the Overrides page shows once there are 30
  ([the residual audit and the drift alarm](2026-12-30-the-residual-audit-and-the-drift-alarm.md)).

## The app

- **`swish ui` becomes Streamlit** and doesn't start it as a second program, so stopping the command
  stops the app. Everything that keeps it private is in the command as well as in
  `.streamlit/config.toml`, since Streamlit looks for that file in the folder it is started from.
- **What the design's check of Streamlit left to be confirmed is confirmed**, with version 1.67.0. On
  127.0.0.1 the app answers this computer and refuses the computer's own network address. With usage
  statistics off, a page asks for nothing outside this computer; an app without that setting tried
  data.streamlit.io. The test tool runs the whole app, and a fragment runs again by itself.
- **Two more settings than the plan had.** Without `showEmailPrompt = false` the first start on a computer
  stops to ask for an email address. `toolbarMode = "minimal"` leaves out the button that offers to host
  the app.
- **The pages are in `ui/views`, and the plan had `ui/pages`.** Streamlit takes a folder called `pages`
  beside the app for its older way of having pages, until the app has run once. A bookmark opened first
  after a start then gave the page by itself: no day, no health light, and no look for a deploy.
- **A deploy doesn't wait for the app.** A live program lists itself and a deploy waits for the list to
  be empty, which with an app left running is never. The app doesn't list itself. It looks for the hold
  file and for a live copy that has moved, says so in place of the page, and asks to be started again.
- **In live the app doesn't watch its files.** Streamlit would have taken up the new code file by file
  while a deploy was moving it.

## How a page asks

- **One visit a page.** A page has one query function that asks for all it shows, and its answer is kept
  for 30 seconds.
- **The last answers are kept for the whole program**, and the plan had each tab keep its own. A tab
  opened while the database is busy then has something to show too.
- **A missing database is said, and not made.** Opening one that isn't there makes an empty file.
- **The health light and the asleep banner read files alone**: the heartbeats, the alerts file and the
  morning's summary. They are right when the database can't be opened, and look again each minute on a
  page left open.
- **A problem that is only logged doesn't color the light**, as `swish status` leaves it out. An alerts
  file that can't be read does, since the watch job takes one for an empty one.
- **A page left open on today moves on at midnight.** One left on another day stays there.

## The Health page

- **The day picked changes the summary, the jobs, the ended requests, the pulls and the waits for the
  database.** What is open, held or waiting is always as it is now.
- **A name two teams' players share isn't a name to match.** It has no player in `ref.id_map` either, and
  its `match_method` says why. The health summary counts the same names.
- **The line for the seed file has the name first name first**, as the file wants it, where the injury
  report prints the last name first.
- **When an alert was last seen isn't shown**: the database is only told of an alert when something else
  about it changes.
- **The open alerts come from the alerts file where the database can't be opened.** Their copy in the
  database is made from that file. The review of part 3.3 asked for it, since the block was left out then
  while the health light still named them.

## What the pages of a game show

- **A run is read at the newest odds a flag can stand on**, market by market. The pricer prices a run
  against every snapshot after it, and against the close for scoring alone. Read at the very newest, a
  game would lose its flags at the tip and a past day would have none.
- **A game's run is its newest live run that passed its checks**, or the one for a scored time by the
  switch on the Slate. A newer run that failed is said beside it. A shadow run is never picked, and the
  Game page shows one only where the address names it.
- **The news beside an old run is the news of its cutoff**, and beside the newest run it is the news of
  now. An old run read against tonight's injury report would look wrong when it was right.
- **The box score opens a chart by the cell**, and the plan had a player's row and then a choice of
  statistic. One click on a number shows how it is spread. A picker of players and of statistics does the
  same without the table.
- **Every statistic a book's over and under is collected on can be charted**, so field goals and free
  throws are there beside the plan's twelve. A double-double has a chance and nothing to chart.
- **The shares beside a chart are the pricer's.** The chart counts the simulated games itself, and a test
  holds the counts to `output.market_projections` for every line of a run.
- **A player's games are those he took the floor in**, as the pricer has it.
- **The day isn't in the pages' links to each other.** It is tied to the date picker, which keeps its day
  from page to page, and Streamlit lets nothing else write it. A game of another day says so.
- **The Slate's changes name the players whose listing changed**, by comparing the report that asked for
  the run with the one before it. The day's first report has none before it, so it names nobody.
- **The flagged bets on the Slate leave out a game that has tipped**, and a day that is over shows what
  was flagged before its tips.
- **"Run again" can find nothing to do.** It asks for a run as news does, so where nothing has changed
  since the last run the answer is "skipped", and the page says so.
- **altair is a direct dependency now**, at the version Streamlit has it locked at.

## My sportsbooks

- **`[ui] my_books` in the outside settings file**, since where a person has accounts is their own.
  Unset, the UI starts with DraftKings and FanDuel. An empty list means every bettable book.
- **A best price that several books post is at mine if one of them is mine.** Books often post the same
  line and price, and the pricer names the first of them by its letters. Going by the name alone left out
  bets that could be made at the very same price. On the made-up game day of the tests it was 4 bets where
  12 were right.
- **On the Edges page the books are in the address**, and a change there lasts for that tab. The settings
  file has what every page starts with.

## The Edges page

- **It has every side the pricer priced for the day's games, and opens on what is flagged at my books.**
  The other statuses are a filter away, and what was held back has a button: the thin markets, the starters
  not confirmed, the markets that moved and the large gaps.
- **Which statuses to read is asked of the database**, since a full day is thousands of bets and the flagged
  are a few dozen. The other filters work on the rows that came back.
- **The bets are in order of `blend_ev`**, the expected profit by the number the flag stands on, and the
  model's own is the last column. The filter for the least value is on it too. The plan had one on the
  blend's edge, which isn't stored, and a page works nothing out.
- **Three ways to read "my books".** The best price of all is at one of them, one of them posts the bet at
  some price, or every bettable book. In the second the price at my books has a column: their easiest line
  and the best price at it, and no value, since the pricer worked that out at the best price alone.
- **A click on a bet opens every book's price on it**, in the snapshot it was priced against, under the
  table. Streamlit's tables have no notes on their cells, so what the plan had in tooltips is there too: the
  blend at the market's line, and what the status means.
- **Every bettable book with the best line and price is marked "best price" there**, and not only the one the
  pricer names.
- **The click is kept by the bet, and not by its row**, since the rows move when prices do.
- **An alternate line is set beside the same line at other books**, since each is a market of its own.
- **A price is old after 20 minutes**, as odds are read every 15. A game that has tipped is grey.
- **The quotes are read by the stretch of snapshots the day needs.** On 46 million made-up quotes the page
  took 1.8 seconds, nearly all of it reading that table from end to end, and 0.4 seconds with the stretch
  given.
- **No stake is suggested and no bet is recorded.** That is a later step.

## Until the edges are confirmed

- **Every flagged bet is called unconfirmed**, on the Slate as well, until the live part of the edge
  confirmation test has passed: 200 flagged props with a close, on 10 dates, and a closing line value above
  zero in 95 percent of the resamples.
- **The numbers are the ones `swish backtest live` stores each morning.** The page doesn't score anything.
- **The rule is written twice**, in `ui/confirmation.py` and in `backtest/bets_report.py`, since the UI may
  not import the backtest. `tests/ui/test_edges_page.py` puts the same cases to both.
- **Scores of before `live_test_from` don't count**, as in the morning's own report.

## The Overrides page

- **The form isn't one of Streamlit's forms.** Those hold everything back until they are sent, and this one
  shows the fields of the type that is picked and warns while an entry is typed.
- **It warns before saving and in the same words as after.** `rules.warnings_before` is what
  `save_override` uses, given what is in force. A test puts the same entries to both. Nothing it says stops
  a save.
- **What was typed stays when a save fails**, whether the database was busy or a reason was missing.
- **The time of entry is read at the click**, so a game that tipped while the form was open is refused.
- **Until a date means through that day.** The entry ends at the midnight after. The last day that can be
  picked is 29 days ahead, within the 30 that are allowed.
- **A note is for a team in the form.** The table takes one for a player, and that has no use yet.
- **The Availability table of the Game page opens the form with the player in it**, in a tab of its own, so
  that the game stays where it was. A game that has tipped has no such link, and neither has one with no tip
  time yet.
- **What an override did is shown as the two runs' projections side by side**, his minutes and points and the
  game's margin and total, as stored. The page doesn't take one from the other.
- **The count toward 30 is of overrides the morning's scoring takes**: the game is over, both runs passed
  their checks, no input was out of date, and the lineups hadn't overtaken it.

## Still to do

- **An override for a game whose tip is moved later ends at the old tip.** The design has it end at the
  tip, and the row keeps the time it was saved with. A pre-tip run whose cutoff is after the old tip
  wouldn't have it. Until that is changed, enter it again when a tip moves.
- **The feature builder and the macro would both have to change** for that, or a tip that moves would
  have to replace the row.
