"""Shared by the Streamlit pages (pages/*.py): the user who signed in on the main page.

Streamlit keeps st.session_state across the pages of one app, so the main page (app.py) signs the user in
and every page reads the same User here. Pages that read the database directly can't run where the app
talks to the agent through the API (deploy/hybrid/); local_only stops them with a clear message there.
"""

import os

import streamlit as st

from components.auth import User
from ui.backend import api_url


def require_user(local_only: bool = False) -> User:
    if local_only and api_url():
        st.info("This page reads the database directly, so it's only available where the app runs next to the "
                "agent (not through the API).")
        st.stop()
    if os.getenv("APP_AUTH", "on").lower() == "off":
        return User("local user", "lead_assessor")
    user = st.session_state.get("user")
    if user is None:
        st.info("Sign in on the main page first.")
        st.stop()
    return user
