# swish.features

The feature builder, with one module for each feature group of the catalog.

- Design: [Features](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.2igu8v8zof5b)
- May import from: common and db.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.
