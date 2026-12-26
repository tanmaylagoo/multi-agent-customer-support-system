from app.db import init
from app.services.llm import respond



response = respond("You are a helpful assistant.", "What is the capital of India?")

print("Response from LLM:", response)