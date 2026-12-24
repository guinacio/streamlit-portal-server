"""A sample app with made-up numbers. It has no portal code in it."""

import math

import streamlit as st

st.set_page_config(page_title="Sales forecast", layout="wide")
st.title("Sales forecast")
region = st.selectbox("Region", ["North", "South", "Coast"])
growth = st.slider("Expected growth per week, in percent", -5, 10, 2)

base = {"North": 120, "South": 95, "Coast": 150}[region]
weeks = [
    base * (1 + growth / 100) ** week * (1 + 0.08 * math.sin(week)) for week in range(12)
]
left, right = st.columns([3, 1])
left.line_chart({"Revenue, thousand": weeks})
right.metric("Week 12", f"{weeks[-1]:.0f}k", f"{weeks[-1] / weeks[0] - 1:+.0%}")
