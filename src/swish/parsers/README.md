# swish.parsers

The nine source parsers, the five builders, name matching and the checks.

- Design: [Parsers](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.33b8djgqasby)
- May import from: common, db and archive.

**Status:** no parser is built yet. The closing-line rules the odds parser will use are here, and the
heave rule the event parser and the chance builder will use.

## What is here

| Module | What it does |
| --- | --- |
| `closing.py` | Which odds prices were taken before a game started, and which snapshot is a game's closing line: the books' start, the real tip from the play-by-play, and the late mark. See [the closing line](../../../docs/decisions/2026-11-25-the-closing-line.md). |
| `heaves.py` | Which shots are end-of-period heaves: the action the feed logs from 2025-26, credited to the team with no player, and the same shot in the seasons before, by the league's rule of 36 feet or more with 3 seconds or less left. See [heaves](../../../docs/decisions/2026-11-30-heaves.md). |
