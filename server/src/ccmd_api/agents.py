"""Agent names: what people say ("Claude", "ChatGPT", "agy") to what CCMD stores.

A handoff can go to one agent (codex), to a family ("claude": any Claude, be it
Claude Code, the desktop app or claude.ai) or to anyone ("any").
"""

from __future__ import annotations

import re

ALIASES = {
    "": "any", "any": "any", "anyone": "any", "anybody": "any",
    "claude": "claude",
    "claude-code": "claude-code", "claudecode": "claude-code", "cc": "claude-code",
    "claude-cli": "claude-code",
    "claude-desktop": "claude-desktop", "claude-app": "claude-desktop", "desktop": "claude-desktop",
    "claude-ai": "claude-ai", "claude-web": "claude-ai", "claudeai": "claude-ai",
    "codex": "codex", "codex-cli": "codex", "codex-app": "codex", "openai-codex": "codex",
    "chatgpt": "chatgpt", "gpt": "chatgpt", "chat-gpt": "chatgpt", "chatgpt-web": "chatgpt",
    "antigravity": "antigravity", "agy": "antigravity", "antigravity-cli": "antigravity",
    "gemini-cli": "antigravity",  # Gemini CLI was replaced by Antigravity CLI (Dec 2026)
    "gemini": "gemini", "gemini-web": "gemini", "google-gemini": "gemini",
}

FAMILIES = {"claude": ("claude-code", "claude-desktop", "claude-ai")}


def canonical(name: str | None) -> str:
    """Normalise a name the way a person would say it: 'Claude Code' -> claude-code."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower().replace(".", "-")).strip("-")
    return ALIASES.get(slug, slug)


def family(agent: str) -> str | None:
    for fam, members in FAMILIES.items():
        if agent in members:
            return fam
    return None


def accepts(to_agent: str, agent: str) -> bool:
    """May `agent` pick up a handoff addressed to `to_agent`?"""
    agent = canonical(agent)
    return to_agent in ("any", agent) or (family(agent) is not None and to_agent == family(agent))


def addressed_to(agent: str) -> list[str]:
    """Every to_agent value that `agent` should see in its inbox."""
    agent = canonical(agent)
    out = ["any", agent]
    if fam := family(agent):
        out.append(fam)
    return out


TO_HELP = ("Who continues the work, in the user's words: Claude, Claude Code, Claude desktop, "
           "claude.ai, Codex, ChatGPT, Antigravity, Gemini, or any. 'Claude' means any Claude")

# Chats that open with a prompt already typed in, from a link.
PREFILL = {"claude-ai": "https://claude.ai/new?q=", "chatgpt": "https://chatgpt.com/?q="}


def pickup_prompt(hid: str) -> str:
    return f"Pick up CCMD handoff {hid} and continue the work."
