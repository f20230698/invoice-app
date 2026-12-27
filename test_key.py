import streamlit as st
from google import genai

client = genai.Client(api_key=st.secrets["GEMINI_API_KEY"])
reply = client.interactions.create(
    model="gemini-3.5-flash-lite",
    input=[{"type": "text", "text": "Reply with exactly: Key works"}],
)
st.success(reply.output_text)
