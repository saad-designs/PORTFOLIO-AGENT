"""LLM router: Groq first (when the prompt fits its free per-minute limit), then Gemini.

Model ids come from the providers' live catalogs; the built-in lists are only a fallback
for when a catalog cannot be fetched. Never logs keys or prompts.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime

import httpx

from pm.clock import PKT

log = logging.getLogger("pm.llm")

GROQ_BASE = "https://api.groq.com/openai/v1"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"

GROQ_PREFERRED = [
    "openai/gpt-oss-120b",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
    "qwen/qwen3-32b",
    "openai/gpt-oss-20b",
]
GROQ_EXCLUDE = ("whisper", "guard", "tts", "playai", "distil", "compound", "embed", "allam")
GEMINI_EXCLUDE = ("image", "tts", "audio", "live", "embedding", "exp", "omni")
GEMINI_FALLBACK = ["gemini-2.5-flash", "gemini-2.5-flash-lite"]

CATALOG_TTL = 6 * 3600
CATALOG_RETRY = 600
DAILY_COOLDOWN = 3600
DEFAULT_COOLDOWN = 60
DISABLE_SECONDS = 24 * 3600
TIMEOUT = 30.0
_VERSION = re.compile(r"gemini-(\d+(?:\.\d+)*)-")
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN = re.compile(r"<think>.*\Z", re.DOTALL | re.IGNORECASE)  # cut off mid-thought


def strip_think(text: str) -> str:
    """Remove reasoning blocks (<think>...</think>) some models put in the reply."""
    text = _THINK.sub("", text)
    text = _THINK_OPEN.sub("", text)
    return text.strip()


@dataclass
class LLMReply:
    text: str
    provider: str
    model: str
    truncated: bool = False  # the provider stopped at the output-token limit


class LLMUnavailable(RuntimeError):
    pass


class _Skip(Exception):
    """This model failed for this request; try the next one."""


def _gemini_sort_key(name: str):
    m = _VERSION.match(name)
    if not m:
        return (1, (), 0, len(name), name)
    version = tuple(-int(p) for p in m.group(1).split("."))  # newest first
    return (0, version, 1 if "-lite" in name else 0, len(name), name)


def _is_daily_quota(body: str) -> bool:
    b = body.lower()
    return "perday" in b or "per day" in b or "daily" in b


class LLMRouter:
    def __init__(self, settings, http: httpx.AsyncClient, clock=time.time):
        self._s = settings
        self._http = http
        self._clock = clock
        self._catalog: dict[str, tuple[list[str] | None, float]] = {}  # provider -> (models, next_refresh)
        self._blacklist: set[str] = set()
        self._cooldown: dict[str, float] = {}
        self._disabled: dict[str, float] = {}
        self._day: str | None = None
        self._stats: dict[str, dict[str, int]] = {}

    # ---- bookkeeping -------------------------------------------------
    def _today(self) -> str:
        return datetime.fromtimestamp(self._clock(), PKT).date().isoformat()

    def _roll_day(self) -> None:
        today = self._today()
        if self._day != today:
            self._day = today
            self._stats = {}

    def _count(self, model: str, key: str) -> None:
        self._roll_day()
        self._stats.setdefault(model, {"calls": 0, "failures": 0})[key] += 1

    def usage(self) -> dict:
        self._roll_day()
        now = self._clock()
        return {
            "models": {m: dict(v) for m, v in self._stats.items()},
            "cooldowns": {m: int(round(t - now)) for m, t in self._cooldown.items() if t > now},
            "blacklisted": sorted(self._blacklist),
            "disabled_providers": {p: int(round(t - now)) for p, t in self._disabled.items() if t > now},
        }

    def _available(self, model: str) -> bool:
        return model not in self._blacklist and self._cooldown.get(model, 0) <= self._clock()

    def _provider_on(self, provider: str, key: str) -> bool:
        return bool(key) and self._disabled.get(provider, 0) <= self._clock()

    # ---- catalogs ----------------------------------------------------
    async def groq_models(self) -> list[str]:
        live = await self._catalog_for("groq", self._fetch_groq)
        if live is None:
            return list(GROQ_PREFERRED)
        out = [m for m in GROQ_PREFERRED if m in live]
        for m in live:
            low = m.lower()
            if m not in out and not any(x in low for x in GROQ_EXCLUDE):
                out.append(m)
        return out

    async def gemini_models(self) -> list[str]:
        live = await self._catalog_for("gemini", self._fetch_gemini)
        if live is None:
            return list(GEMINI_FALLBACK)
        keep = [m for m in live if "flash" in m and not any(x in m for x in GEMINI_EXCLUDE)]
        return sorted(dict.fromkeys(keep), key=_gemini_sort_key)

    async def _catalog_for(self, provider: str, fetch) -> list[str] | None:
        cached = self._catalog.get(provider)
        now = self._clock()
        if cached and now < cached[1]:
            return cached[0]
        try:
            models = await fetch()
        except Exception as exc:  # noqa: BLE001 - any failure -> fallback list
            log.warning("%s catalog fetch failed: %s", provider, type(exc).__name__)
            # keep serving the last good catalog if we have one
            stale = cached[0] if cached else None
            self._catalog[provider] = (stale, now + CATALOG_RETRY)
            return stale
        self._catalog[provider] = (models, now + CATALOG_TTL)
        return models

    async def _fetch_groq(self) -> list[str]:
        r = await self._http.get(f"{GROQ_BASE}/models", headers={"Authorization": f"Bearer {self._s.groq_api_key}"},
                                 timeout=TIMEOUT)
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", []) if m.get("id")]

    async def _fetch_gemini(self) -> list[str]:
        names: list[str] = []
        token = None
        for _ in range(5):
            params = {"pageToken": token} if token else None
            r = await self._http.get(f"{GEMINI_BASE}/models", params=params,
                                     headers={"x-goog-api-key": self._s.google_api_key}, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()
            for m in data.get("models", []):
                if "generateContent" in m.get("supportedGenerationMethods", []):
                    names.append(m["name"].removeprefix("models/"))
            token = data.get("nextPageToken")
            if not token:
                break
        return names

    # ---- completion --------------------------------------------------
    async def complete(self, system: str, messages: list[dict], max_output_tokens: int = 1500) -> LLMReply:
        est = (len(system) + sum(len(m.get("content", "")) for m in messages)) / 4
        tried: set[str] = set()
        if self._provider_on("groq", self._s.groq_api_key) and est <= self._s.groq_max_input_tokens:
            for model in await self.groq_models():
                reply = await self._attempt("groq", model, tried,
                                            lambda m: self._call_groq(m, system, messages, max_output_tokens))
                if reply:
                    return reply
        if self._provider_on("gemini", self._s.google_api_key):
            for model in await self.gemini_models():
                reply = await self._attempt("gemini", model, tried,
                                            lambda m: self._call_gemini(m, system, messages, max_output_tokens))
                if reply:
                    return reply
        raise LLMUnavailable("no LLM provider could answer")

    async def _attempt(self, provider: str, model: str, tried: set, call) -> LLMReply | None:
        if model in tried or not self._available(model):
            return None
        if self._disabled.get(provider, 0) > self._clock():  # disabled mid-loop by a 401
            return None
        tried.add(model)
        self._count(model, "calls")
        try:
            text, truncated = await call(model)
        except _Skip:
            self._count(model, "failures")
            return None
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            log.warning("%s %s failed: %s", provider, model, type(exc).__name__)
            self._count(model, "failures")
            return None
        return LLMReply(text=text, provider=provider, model=model, truncated=truncated)

    def _handle_error(self, provider: str, model: str, r: httpx.Response) -> None:
        code = r.status_code
        log.warning("%s %s -> HTTP %s", provider, model, code)
        now = self._clock()
        if code == 404:
            self._blacklist.add(model)
        elif code == 429:
            if _is_daily_quota(r.text):
                secs = DAILY_COOLDOWN
            else:
                try:
                    secs = float(r.headers.get("retry-after", DEFAULT_COOLDOWN))
                except ValueError:
                    secs = DEFAULT_COOLDOWN
            self._cooldown[model] = now + secs
        elif code == 401:
            self._disabled[provider] = now + DISABLE_SECONDS
        # 413 and everything else: skip for this request only
        raise _Skip()

    async def _call_groq(self, model, system, messages, max_tokens) -> tuple[str, bool]:
        body = {"model": model, "messages": [{"role": "system", "content": system}, *messages],
                "max_tokens": max_tokens, "temperature": 0.2}
        r = await self._http.post(f"{GROQ_BASE}/chat/completions", json=body, timeout=TIMEOUT,
                                  headers={"Authorization": f"Bearer {self._s.groq_api_key}"})
        if r.status_code != 200:
            self._handle_error("groq", model, r)
        choice = r.json()["choices"][0]
        text = strip_think(choice["message"].get("content") or "")
        if not text:
            raise _Skip()
        return text, choice.get("finish_reason") == "length"

    async def _call_gemini(self, model, system, messages, max_tokens) -> tuple[str, bool]:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "model" if m["role"] == "assistant" else "user",
                          "parts": [{"text": m["content"]}]} for m in messages],
            "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.2},
        }
        r = await self._http.post(f"{GEMINI_BASE}/models/{model}:generateContent", json=body, timeout=TIMEOUT,
                                  headers={"x-goog-api-key": self._s.google_api_key})
        if r.status_code != 200:
            self._handle_error("gemini", model, r)
        cand = r.json()["candidates"][0]
        parts = cand["content"]["parts"]
        # skip "thought" parts (Gemini thinking summaries) and <think> blocks
        text = strip_think("".join(p.get("text", "") for p in parts if not p.get("thought")))
        if not text:
            raise _Skip()
        return text, cand.get("finishReason") == "MAX_TOKENS"