# How alerts reach the phone

Decided 2026-11-20, while building scheduler step J6: the watch job, the alerts, the morning message,
the daily health summary and the two checks at healthchecks.io. The Scheduler tab says what an alert
is and when one is sent. This note records the choices it left open.

## The alerts are a file first

The design keeps alerts in `ops.alerts`. The watch job keeps them in `state/alerts/alerts.json` and
loads the table from it, as the lanes do with the run log.

- The watch must work when the database can't be opened, which is one of the mornings an alert
  matters most. Every check reads files only: heartbeats, the run log, host states, the day's plan.
- The file is small, written whole under a lock, and holds what the rules need to remember: when each
  alert opened and was sent, when messages went in the last hour, and whether today's morning
  message has gone.
- The table is loaded only when an alert opens, closes, is sent or changes level. The time an open
  alert was last seen moves every minute and is brought up to date at the next such change.

The health summary is kept the same way: a file under `state/health` that the morning message reads,
then `ops.health_checks`.

## What each rule means in practice

- **One alert for one problem.** A problem has a key, such as `job_gave_up/morning_chain.collect/2026-11-19`.
  While a check keeps finding it, it is the same alert. It is sent once and again every 24 hours, and
  closes the first minute its check runs and doesn't find it.
- **No storms.** At most three messages go in an hour. When more alerts are waiting than there is
  room for, the last message names three of them and gives the count, and all of them count as sent.
  So 50 failures at once are three messages: two alerts and "48 more problems".
- **Quiet hours are Eastern,** like every other time in the jobs file. An alert that opens in the
  night waits. When the quiet hours end, it waits up to an hour more for the morning message to
  carry it, and goes on its own if that message never comes.
- **The morning message is a daily job** in the react lane at 7:30 AM Eastern. It is retried like any
  daily job, and is never sent late for a day that has passed, so two days asleep bring one message.
  It doesn't count towards the three an hour.
- **Without Pushover keys nothing is sent** and the alerts stay unsent, so the first minute after the
  keys are added sends what is open. Every message is written to the day's `messages.jsonl` either way.
- **A message Pushover didn't take** is tried again after five minutes, or after an hour if Pushover
  refused it, which means a wrong key.
- **What was sent is written down before anything else is sent** (after review). The alerts file is saved
  before each message, so a program that stops part way knows which ones went. On a disk so full that it
  can't be saved nothing is sent at all, since every minute would send the same message again. The disk's
  own alert goes out long before that, at 20 GB. A line that can't be added to `messages.jsonl` stops
  nothing.
- **What went wrong yesterday stays open until the morning message has gone** (after review). A missed
  snapshot closed at 6 AM, with the day it was planned for, and a run that failed closed twelve hours
  after it had. The message goes at 7:30, so it never named the one, nor the other when it failed before
  7:30 PM.

## An hour without a network sends one alert

Without a network every timed pull fails, the hosts stop, labeled snapshots are missed, and nothing
can be sent to say so. The design asks for one alert out of all that.

- **How it is seen.** No source can be reached when at least two hosts have failed since any host
  last answered. One host failing says nothing about the network. The watch notes each minute when a
  host last answered, because a host's own file forgets that once it fails.
- **Its level.** On a game day it goes to the phone once it has lasted an hour. On a day without games,
  or for a shorter time, it waits for the morning message.
- **When it began.** With the first of the failures that showed it. At first it was counted from the last
  answer. But nothing is asked for between the morning's collect run and the pulls of 9 AM, so one bad
  minute at 9 AM went to the phone as an outage of three hours (after review).
- **When it is sent.** Not while it lasts: Pushover can't be reached either. Once a source answers
  again, the alert stays open until the phone has been told, and says from when to when nothing
  answered. Then it closes.
- **What follows from it is not sent.** While nothing can be reached, a missed labeled snapshot, the
  failing timed pulls, the failing game-day signal and a stopped host are kept at the morning level. A snapshot whose time fell in
  an outage the phone was told about stays there, until the morning message has listed it. The time
  without a network doesn't count towards a host's three hours. At first they started again when the
  network was back, so one bad minute could put off by three hours an alert that was nearly due (after
  review).
- **A shorter outage that costs a labeled snapshot** sends that snapshot's alert once the network is
  back, since the design sends a missed labeled snapshot at once.

While it lasts, the game-day signal stops reaching healthchecks.io, and that email is the alert that
arrives during the hour. The integration test replays a game day with nothing answering from 4:00 PM
to 5:05 PM: the phone gets one message, a few minutes after 5:05 PM.

## The outside watcher is paused through its API

The design has the fetch lane pause the game-day check after the last tip. healthchecks.io pauses a
check through its management API, which needs a project API key beside the two ping addresses.

- With the key, the fetch lane pauses the check at its first start after the day's last timed pull,
  and the next game day's first signal resumes it.
- Without the key the check is left running and emails every evening. `swish alerts --test` and the
  setup steps say so.
- A signal that didn't arrive, or a check that wasn't paused, fails the job (after review). It used to be
  said in the job's log alone, so an API key that was taken back would only have shown as an email each
  evening. A signal that goes after the check was paused, as when a tip is moved to later the same evening,
  clears the pause, and the check is paused again after that tip.
- A day whose pulse never went is not paused. If the laptop was closed all day, the check is already
  down and has said so, and pausing it would hide that.
- The check's period and grace are set at healthchecks.io, not here: 5 minutes and 15, so 20 minutes
  without a signal brings its email. The morning chain's check is one signal a day with a grace of
  six hours.

## What is left for later steps

- The health summary has the items whose components exist: pulls, credits, lanes, the morning chain
  and disk. Games, names, runs, backups and model arrive with the parsers, the projections, the
  backup step and the backtest harness.
- The alerts for a late injury report and for referees that aren't posted need the collectors to say
  what "late" is, and are theirs to add as a check.
- A scored run that failed or was missed arrives with the run queue, step J7.
