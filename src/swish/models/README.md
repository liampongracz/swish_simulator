# swish.models

The baseline, minutes and possession models: fitting and loading.

- Design: [Minutes and rotation](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.qrbpcd5qkbee) and [Possession model](https://docs.google.com/document/d/1dSMqilE7oqz1ozIgC_x8L93159iwZ1p5DiAaTuVWcJY/edit?tab=t.dx47u1vh3uho)
- May import from: common, db and features.
- Reads nothing from the market schema, and no view or macro built on it. The models never see betting lines, and `tests/test_market_wall.py` holds that.
