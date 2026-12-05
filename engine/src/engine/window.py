"""The model's window: how many tokens a text takes, counted without the model's tokenizer.

When a conversation is longer than the window, Ollama keeps the rules and the newest message and
drops the others: the question with the facts of the workspace went, and an explanation said the
researcher had no data (demo, 1 Dec). What is given is therefore measured before it is sent.
"""

import re

CONTEXT = 8192  # tokens; the num_ctx Magon asks Ollama for
WORD = re.compile(r"[A-Za-zÀ-ÿ]+")
SYMBOL = re.compile(r"[^A-Za-zÀ-ÿ\s]")


def tokens(text: str) -> int:
    """A count that is never below qwen2.5's own: measured on 1 Dec against Ollama's count, it
    was 5 to 18% above it for the rules, the board and a fact sheet full of numbers. A word
    takes about 1.25 tokens and each digit, sign or bracket about one; counting four characters
    a token instead undercounted the fact sheet."""
    return int(len(WORD.findall(text)) * 1.25 + len(SYMBOL.findall(text)) * 1.2)
