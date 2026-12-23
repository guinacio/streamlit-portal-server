"""A sample app with made-up numbers. It has no portal code in it."""

import streamlit as st

st.set_page_config(page_title="Price simulator")
st.title("Price simulator")
price = st.slider("Price", 10.0, 40.0, 24.0, 0.5)
cost = st.slider("Cost", 5.0, 30.0, 15.0, 0.5)
units = max(0, round(2000 - 45 * price))
st.metric("Units per month", units)
st.metric("Margin per month", f"{(price - cost) * units:,.0f}")
