"""What the gate handed to this process, and one database object for all sessions."""

from __future__ import annotations

import os

import streamlit as st

from streamlit_portal.config import PREFIX, Config, load
from streamlit_portal.core.db import Database


@st.cache_resource
def config() -> Config:
    return load()


@st.cache_resource
def db() -> Database:
    return Database(config().database)


def key() -> bytes:
    return bytes.fromhex(os.environ.get(PREFIX + "UI_KEY", ""))
