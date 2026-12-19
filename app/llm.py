"""Thin OpenAI wrapper: timeouts, retries and a log line (model, latency, tokens, cost) for every call."""
import os, time, logging
from openai import OpenAI

log = logging.getLogger("llm")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "gpt-4o-mini")
EMBED_MODEL = "text-embedding-3-small"
# USD per 1M tokens
PRICES = {"gpt-4o-mini": (0.15, 0.60), "gpt-4o": (2.50, 10.0), EMBED_MODEL: (0.02, 0.0)}
_client = None


def client():
    global _client
    if _client is None:
        _client = OpenAI(timeout=30, max_retries=3)      # SDK retries 429/5xx with backoff
    return _client


def cost(model, prompt, completion):
    pi, po = PRICES.get(model, (0, 0))
    return (prompt * pi + completion * po) / 1_000_000


def embed(texts):
    t = time.time()
    r = client().embeddings.create(model=EMBED_MODEL, input=texts)
    log.info("embed model=%s n=%d tokens=%d cost=$%.6f latency=%.2fs", EMBED_MODEL, len(texts),
             r.usage.total_tokens, cost(EMBED_MODEL, r.usage.total_tokens, 0), time.time() - t)
    return [d.embedding for d in r.data]


def chat(messages, tools=None):
    t = time.time()
    r = client().chat.completions.create(model=CHAT_MODEL, messages=messages, tools=tools, temperature=0,
                                         max_tokens=500)
    u = r.usage
    c = cost(CHAT_MODEL, u.prompt_tokens, u.completion_tokens)
    log.info("chat model=%s prompt=%d completion=%d cost=$%.6f latency=%.2fs", CHAT_MODEL, u.prompt_tokens,
             u.completion_tokens, c, time.time() - t)
    return r.choices[0].message, u.prompt_tokens, u.completion_tokens, c
