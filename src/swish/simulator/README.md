# swish.simulator

The run steps, the three stages, run files and the run checks.

- Design: [Simulator](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.42cjmqjnnfer)
- May import from: common, db, features, models and overrides.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.
