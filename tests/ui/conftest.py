"""What every test of the UI starts from: nothing kept from the test before, and a set time."""

from collections.abc import Iterator

import pytest
import streamlit as st

from swish.ui import data
from tests.ui.helpers import NOW


@pytest.fixture(autouse=True)
def _nothing_kept() -> Iterator[None]:
    """The app keeps answers for every tab of one program, and the tests are one program."""
    st.cache_data.clear()
    st.cache_resource.clear()
    yield
    st.cache_data.clear()
    st.cache_resource.clear()


@pytest.fixture(autouse=True)
def _a_set_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data, "now", lambda: NOW)
