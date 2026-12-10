import httpx
import pytest
import respx

from pm.config import Settings
from pm.llm.router import LLMRouter, LLMUnavailable

GROQ_CHAT = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS = "https://api.groq.com/openai/v1/models"
GEM_MODELS = "https://generativelanguage.googleapis.com/v1beta/models"


def gem_gen(model):
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def groq_ok(text="hi"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def gem_ok(text="gem"):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


def groq_catalog(*ids):
    return httpx.Response(200, json={"data": [{"id": i} for i in ids]})


def gem_catalog(*names):
    return httpx.Response(200, json={"models": [
        {"name": f"models/{n}", "supportedGenerationMethods": ["generateContent"]} for n in names]})


class Clock:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def settings(**kw):
    base = dict(groq_api_key="gk", google_api_key="ggk", groq_max_input_tokens=5500)
    base.update(kw)
    return Settings(_env_file=None, **base)


MSGS = [{"role": "user", "content": "hello"}]


async def make(clock=None, **kw):
    http = httpx.AsyncClient()
    return LLMRouter(settings(**kw), http, clock or Clock()), http


@respx.mock
async def test_groq_order_filters_retired_models():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog(
        "qwen/qwen3-32b", "openai/gpt-oss-120b", "whisper-large-v3", "llama-guard-4",
        "some/other-chat", "openai/gpt-oss-20b"))
    route = respx.post(GROQ_CHAT).mock(return_value=groq_ok())
    router, http = await make()
    r = await router.complete("sys", MSGS)
    assert (r.provider, r.model, r.text) == ("groq", "openai/gpt-oss-120b", "hi")
    assert route.calls.last.request.headers["authorization"] == "Bearer gk"
    # force failures to reveal the full order (retired maverick must never be tried)
    route.mock(return_value=httpx.Response(500))
    respx.get(GEM_MODELS).mock(return_value=gem_catalog())
    router2, _ = await make()
    with pytest.raises(LLMUnavailable):
        await router2.complete("sys", MSGS)
    tried = [__import__("json").loads(c.request.content)["model"] for c in route.calls][1:]
    assert tried == ["openai/gpt-oss-120b", "qwen/qwen3-32b", "openai/gpt-oss-20b", "some/other-chat"]
    await http.aclose()


@respx.mock
async def test_oversized_prompt_goes_to_gemini():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b"))
    groq = respx.post(GROQ_CHAT).mock(return_value=groq_ok())
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.5-flash-lite", "gemini-3.8-flash"))
    gem = respx.post(gem_gen("gemini-3.8-flash")).mock(return_value=gem_ok())
    router, http = await make()
    r = await router.complete("s" * 30000, MSGS)
    assert (r.provider, r.model, r.text) == ("gemini", "gemini-3.8-flash", "gem")
    assert groq.call_count == 0 and gem.call_count == 1
    await http.aclose()


@respx.mock
async def test_413_does_not_cooldown():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b"))
    route = respx.post(GROQ_CHAT).mock(side_effect=[httpx.Response(413), groq_ok("second")])
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.8-flash"))
    respx.post(gem_gen("gemini-3.8-flash")).mock(return_value=gem_ok())
    router, http = await make()
    r1 = await router.complete("sys", MSGS)
    assert r1.provider == "gemini"
    r2 = await router.complete("sys", MSGS)
    assert (r2.provider, r2.text) == ("groq", "second")
    assert router.usage()["cooldowns"] == {}
    await http.aclose()


@respx.mock
async def test_404_blacklists():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b", "qwen/qwen3-32b"))
    route = respx.post(GROQ_CHAT).mock(side_effect=[httpx.Response(404), groq_ok(), groq_ok()])
    router, http = await make()
    r = await router.complete("sys", MSGS)
    assert r.model == "qwen/qwen3-32b"
    r = await router.complete("sys", MSGS)
    assert r.model == "qwen/qwen3-32b"
    assert router.usage()["blacklisted"] == ["openai/gpt-oss-120b"]
    await http.aclose()


@respx.mock
async def test_all_down_raises_llm_unavailable():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b"))
    respx.post(GROQ_CHAT).mock(return_value=httpx.Response(500))
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.8-flash"))
    respx.post(gem_gen("gemini-3.8-flash")).mock(side_effect=httpx.ConnectTimeout("x"))
    router, http = await make()
    with pytest.raises(LLMUnavailable):
        await router.complete("sys", MSGS)
    u = router.usage()["models"]
    assert u["openai/gpt-oss-120b"]["failures"] == 1 and u["gemini-3.8-flash"]["failures"] == 1
    await http.aclose()


@respx.mock
async def test_gemini_key_in_header_not_url():
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.8-flash"))
    route = respx.post(gem_gen("gemini-3.8-flash")).mock(return_value=gem_ok())
    router, http = await make(groq_api_key="")
    await router.complete("SYS", [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"},
                                  {"role": "user", "content": "q2"}])
    req = route.calls.last.request
    assert req.headers["x-goog-api-key"] == "ggk"
    assert "ggk" not in str(req.url) and "key=" not in str(req.url)
    body = __import__("json").loads(req.content)
    assert body["systemInstruction"]["parts"][0]["text"] == "SYS"
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["generationConfig"]["temperature"] == 0.2
    await http.aclose()


@respx.mock
async def test_gemini_catalog_pagination_and_ordering():
    respx.get(GEM_MODELS).mock(side_effect=[
        httpx.Response(200, json={"nextPageToken": "t", "models": [
            {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.8-flash-lite", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-embedding-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.8-flash-image", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-pro", "supportedGenerationMethods": ["generateContent"]}]}),
        httpx.Response(200, json={"models": [
            {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.9-flash", "supportedGenerationMethods": ["embedContent"]}]}),
    ])
    router, http = await make(groq_api_key="")
    assert await router.gemini_models() == [
        "gemini-3.8-flash", "gemini-3.8-flash-lite", "gemini-3.5-flash", "gemini-3.5-flash-lite",
        "gemini-flash-latest"]
    await http.aclose()


@respx.mock
async def test_daily_quota_429_cools_down_one_hour_and_other_429_uses_retry_after():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b", "qwen/qwen3-32b"))
    respx.post(GROQ_CHAT).mock(side_effect=[
        httpx.Response(429, text="Rate limit: tokens per day (TPD) reached"),
        httpx.Response(429, headers={"retry-after": "17"}, text="slow down"),
        httpx.Response(429), ])
    respx.get(GEM_MODELS).mock(return_value=gem_catalog())
    router, http = await make()
    with pytest.raises(LLMUnavailable):
        await router.complete("sys", MSGS)
    cd = router.usage()["cooldowns"]
    assert cd["openai/gpt-oss-120b"] == 3600
    assert cd["qwen/qwen3-32b"] == 17
    await http.aclose()


@respx.mock
async def test_gemini_perday_body_is_daily_quota():
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.8-flash"))
    respx.post(gem_gen("gemini-3.8-flash")).mock(return_value=httpx.Response(
        429, json={"error": {"message": "Quota exceeded for GenerateRequestsPerDayPerProjectPerModel"}}))
    router, http = await make(groq_api_key="")
    with pytest.raises(LLMUnavailable):
        await router.complete("sys", MSGS)
    assert router.usage()["cooldowns"] == {"gemini-3.8-flash": 3600}
    await http.aclose()


@respx.mock
async def test_cooldown_expires_with_clock():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b"))
    route = respx.post(GROQ_CHAT).mock(side_effect=[httpx.Response(429, headers={"retry-after": "30"}), groq_ok()])
    respx.get(GEM_MODELS).mock(return_value=gem_catalog())
    clock = Clock()
    router, http = await make(clock)
    with pytest.raises(LLMUnavailable):
        await router.complete("sys", MSGS)
    clock.t += 31
    r = await router.complete("sys", MSGS)
    assert r.model == "openai/gpt-oss-120b"
    await http.aclose()


@respx.mock
async def test_401_disables_provider_24h():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b", "qwen/qwen3-32b"))
    groq = respx.post(GROQ_CHAT).mock(return_value=httpx.Response(401))
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.8-flash"))
    respx.post(gem_gen("gemini-3.8-flash")).mock(return_value=gem_ok())
    clock = Clock()
    router, http = await make(clock)
    r = await router.complete("sys", MSGS)
    assert r.provider == "gemini" and groq.call_count == 1
    assert router.usage()["disabled_providers"] == {"groq": 86400}
    await router.complete("sys", MSGS)
    assert groq.call_count == 1
    await http.aclose()


@respx.mock
async def test_catalog_failure_falls_back_to_builtin_list_and_retries_later():
    cat = respx.get(GROQ_MODELS).mock(return_value=httpx.Response(500))
    route = respx.post(GROQ_CHAT).mock(return_value=groq_ok())
    clock = Clock()
    router, http = await make(clock, google_api_key="")
    r = await router.complete("sys", MSGS)
    assert r.model == "openai/gpt-oss-120b"
    await router.complete("sys", MSGS)
    assert cat.call_count == 1  # not retried inside 10 minutes
    clock.t += 601
    cat.mock(return_value=groq_catalog("qwen/qwen3-32b"))
    r = await router.complete("sys", MSGS)
    assert cat.call_count == 2 and r.model == "qwen/qwen3-32b"
    await http.aclose()


@respx.mock
async def test_gemini_catalog_failure_uses_builtin():
    respx.get(GEM_MODELS).mock(return_value=httpx.Response(503))
    router, http = await make(groq_api_key="")
    models = await router.gemini_models()
    assert models and all("flash" in m for m in models)
    await http.aclose()


@respx.mock
async def test_usage_counts_reset_at_pkt_midnight():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b"))
    respx.post(GROQ_CHAT).mock(return_value=groq_ok())
    clock = Clock(1_700_000_000.0)  # 2023-11-14 22:13 UTC = 03:13 PKT Nov 15
    router, http = await make(clock, google_api_key="")
    await router.complete("sys", MSGS)
    assert router.usage()["models"]["openai/gpt-oss-120b"] == {"calls": 1, "failures": 0}
    clock.t += 86400
    assert router.usage()["models"] == {}
    await http.aclose()


async def test_no_keys_raises():
    router, http = await make(groq_api_key="", google_api_key="")
    with pytest.raises(LLMUnavailable):
        await router.complete("sys", MSGS)
    await http.aclose()

# ---- truncation and <think> blocks (item 16) ----

@respx.mock
async def test_groq_finish_reason_length_marks_truncated_and_think_stripped():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b"))
    route = respx.post(GROQ_CHAT).mock(return_value=httpx.Response(200, json={"choices": [{
        "message": {"content": "<think>reasoning\nmore</think>\nThe answer"},
        "finish_reason": "length"}]}))
    router, http = await make()
    r = await router.complete("sys", MSGS)
    assert r.text == "The answer" and r.truncated is True
    assert __import__("json").loads(route.calls.last.request.content)["max_tokens"] == 1500
    route.mock(return_value=httpx.Response(200, json={"choices": [{
        "message": {"content": "Full"}, "finish_reason": "stop"}]}))
    r = await router.complete("sys", MSGS)
    assert r.text == "Full" and r.truncated is False
    await http.aclose()


@respx.mock
async def test_gemini_max_tokens_marks_truncated():
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.8-flash"))
    gem = respx.post(gem_gen("gemini-3.8-flash")).mock(return_value=httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "Half an ans"}]},
                        "finishReason": "MAX_TOKENS"}]}))
    router, http = await make(groq_api_key="")
    r = await router.complete("sys", MSGS)
    assert r.provider == "gemini" and r.text == "Half an ans" and r.truncated is True
    body = __import__("json").loads(gem.calls.last.request.content)
    assert body["generationConfig"]["maxOutputTokens"] == 1500
    gem.mock(return_value=httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "Done"}]}, "finishReason": "STOP"}]}))
    assert (await router.complete("sys", MSGS)).truncated is False
    await http.aclose()


def test_strip_think_handles_unclosed_and_multiple_blocks():
    from pm.llm.router import strip_think
    assert strip_think("<think>a</think>x<THINK>b</THINK> y") == "x y"
    assert strip_think("answer <think>cut off mid tho") == "answer"
    assert strip_think("<think>only thinking</think>") == ""


@respx.mock
async def test_reply_that_is_only_thinking_falls_through_to_next_model():
    respx.get(GROQ_MODELS).mock(return_value=groq_catalog("openai/gpt-oss-120b"))
    respx.post(GROQ_CHAT).mock(return_value=groq_ok("<think>hmm</think>"))
    respx.get(GEM_MODELS).mock(return_value=gem_catalog("gemini-3.8-flash"))
    respx.post(gem_gen("gemini-3.8-flash")).mock(return_value=gem_ok("real"))
    router, http = await make()
    r = await router.complete("sys", MSGS)
    assert (r.provider, r.text) == ("gemini", "real")
    await http.aclose()