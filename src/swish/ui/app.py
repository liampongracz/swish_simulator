"""The app: ``swish ui`` has Streamlit run this file, and again on every click.

It draws what every page has around it and then the page. A page is a file in ``views`` that asks
``swish.ui.queries`` for stored rows and shows them. Nothing is worked out in a page.

The folder must not be called ``pages``. Streamlit takes a folder of that name beside the app for its older
way of having pages, until the app has run once. A bookmark opened first after a start then gives the page
alone, with no day, no health light and no look for a deploy.
"""

import streamlit as st

from swish.ui import chrome

st.set_page_config(page_title="Swish", page_icon=":material/sports_basketball:", layout="wide")
chrome.started()
page = st.navigation(
    [
        st.Page("views/slate.py", title="Slate", icon=":material/calendar_today:", default=True),
        st.Page("views/game.py", title="Game", icon=":material/sports_basketball:"),
        st.Page("views/edges.py", title="Edges", icon=":material/trending_up:"),
        st.Page("views/parlay.py", title="Parlay", icon=":material/link:"),
        st.Page("views/overrides.py", title="Overrides", icon=":material/edit_note:"),
        st.Page("views/performance.py", title="Performance", icon=":material/query_stats:"),
        st.Page("views/audit.py", title="Audit", icon=":material/troubleshoot:"),
        st.Page("views/health.py", title="Health", icon=":material/monitor_heart:"),
    ]
)
chrome.room()
chrome.sidebar()
chrome.asleep_banner()
page.run()
