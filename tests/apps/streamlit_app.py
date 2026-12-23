"""An ordinary Streamlit app. It knows nothing about the portal."""

import streamlit as st

st.title("Plain Streamlit app")
name = st.text_input("Your name")
if name:
    st.write(f"Hello {name}")
file = st.file_uploader("A file")
if file:
    st.write(f"Received {len(file.getvalue())} bytes")
st.download_button("Download", b"x" * 5000, "report.txt")
