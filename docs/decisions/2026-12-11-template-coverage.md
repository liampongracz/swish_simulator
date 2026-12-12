# Template coverage

Counted 2026-12-11 on 2024-25, before stage 2's rotation timeline is built. The design asks for it
first, under "Coverage first" in the Minutes and rotation tab: how often a past team-game had at
least five rotations of its coach's that fit, which "sets how much work the step-by-step model
deserves. If coverage is around 90 percent, it can stay simple." The count is `swish backtest
templates`, in `swish.backtest.templates`.

## What was counted

For each team in each game, the library is the team's earlier games of this season and last under
the same coach. A rotation fits when every one of its starters who could play that night started.
Its starters and top three reserves who couldn't play are the ones a replacement would stand in
for. The design puts no limit on how many, so the count is shown at none, at most one, at most two
and any number.

## On 2024-25

`uv run swish backtest templates --from 2024-10-22 --to 2025-04-13`, 2,460 team-games in 1,230
games. The share with five or more rotations that fit:

| Replaced at most | Every game | Competitive games |
| --- | --- | --- |
| None | 21.3% | 17.8% |
| One | 52.3% | 46.3% |
| Two | 74.4% | 67.7% |
| Any number | 93.9% | 92.8% |

With any number replaced, by the games the team had played under its coach, this season and last:

| Games under the coach | Team-games | Every game | Competitive games |
| --- | --- | --- | --- |
| Under 10 | 92 | 31.5% | 23.9% |
| 10 to 19 | 80 | 78.8% | 76.2% |
| 20 to 39 | 165 | 87.9% | 84.2% |
| 40 or more | 2,123 | 97.6% | 97.1% |

Ten team-games had no earlier game under the coach.

## What it settles

- **The step-by-step model stays simple.** Coverage is above the design's 90 percent, with the
  library of every game and with the competitive games alone.
- **What it has to cover is a new coach's first weeks.** Under 10 games with a coach a third of
  team-games are covered. From 40 games on the library is short for about one team-game in forty.
- **The replacement rule carries more than the fallback does.** Five rotations that need at most
  two of their eight replaced are there for 74.4 percent of team-games. Another fifth of
  team-games lean on rotations with three or more replaced, which is where the design expects an
  edited rotation to be stretched furthest. So who takes an absent player's spells (B13) is where
  step 2.1a's work goes, and whether a limit on replacements is needed is for its realism checks
  to say.
