import importlib
import importlib.util
import json
import os
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class Turn:
    text: str
    calls: list
    stop: str
    usage: dict
    seconds: float


def empty_usage() -> dict:
    return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}


class Provider:
    """A model behind a conversation. The model is held fixed in a
    comparison; the harness around it is what Toolapalooza measures.

    A plug-in subclasses this, takes model= plus any --opt key=value as
    keyword arguments, and is named as module:Class or path/file.py:Class."""

    name = "abstract"
    # Tokens the model can take: the naive baseline checks its tool
    # definitions against this. Any provider takes --opt context=N.
    context = 200_000

    def __init__(self, model: str):
        self.model = model

    def conversation(self, system: str, user: str, tools: list[dict]) -> "Conversation":
        """tools: [{name, description, input_schema}], fixed for the conversation."""
        raise NotImplementedError

    def check(self) -> str:
        t = self.conversation("Answer with the single word OK.", "Are you there?", []).next()
        return f"stop {t.stop}, {t.usage['input']} in, {t.usage['output']} out, {t.seconds:.1f}s: {t.text.strip()[:40]!r}"


class Conversation:
    def next(self) -> Turn:
        raise NotImplementedError

    def reply(self, results: list[tuple[str, str, bool]]):
        """Results for the last turn's calls, as (call id, text, is_error)."""
        raise NotImplementedError


class AnthropicProvider(Provider):
    """Claude through the official SDK (pip install anthropic). Options:

    base_url     a gateway in front of the API
    effort       low, medium, high, xhigh or max (default: the model's own)
    max_tokens   per response (default 16000)
    fallbacks    "default" turns on server-side refusal fallbacks. Off by
                 default: a fallback answers with another model, and a
                 comparison holds the model fixed.
    """

    name = "anthropic"

    def __init__(self, model="claude-opus-5-5", base_url=None, effort=None, max_tokens="16000", fallbacks=None):
        super().__init__(model)
        import anthropic
        self.anthropic = anthropic
        self.client = anthropic.Anthropic(base_url=base_url, max_retries=8)
        self.effort, self.max_tokens, self.fallbacks = effort, int(max_tokens), fallbacks

    def conversation(self, system, user, tools):
        return AnthropicConversation(self, system, user, tools)


class AnthropicConversation(Conversation):
    def __init__(self, p, system, user, tools):
        self.p, self.system = p, system
        self.tools = [{"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]}
                      for t in tools]
        self.messages = [{"role": "user", "content": user}]

    def next(self):
        kw = {"model": self.p.model, "max_tokens": self.p.max_tokens, "system": self.system,
              "messages": self.messages, "cache_control": {"type": "ephemeral"}}
        if self.tools:
            kw["tools"] = self.tools
        if self.p.effort:
            kw["output_config"] = {"effort": self.p.effort}
        t0 = time.monotonic()
        if self.p.fallbacks:
            r = self.p.client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                                   fallbacks=self.p.fallbacks, **kw)
        else:
            r = self.p.client.messages.create(**kw)
        # The whole content goes back, thinking blocks included, so the next
        # request extends this one and its prefix stays cached.
        self.messages.append({"role": "assistant", "content": r.content})
        u = r.usage
        usage = {"input": u.input_tokens, "output": u.output_tokens,
                 "cache_read": u.cache_read_input_tokens or 0, "cache_write": u.cache_creation_input_tokens or 0}
        text = "".join(b.text for b in r.content if b.type == "text")
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in r.content if b.type == "tool_use"]
        return Turn(text, calls, r.stop_reason, usage, time.monotonic() - t0)

    def reply(self, results):
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": i, "content": text, "is_error": err} for i, text, err in results]})


class OpenAIProvider(Provider):
    """Any OpenAI-compatible chat completions server: llama.cpp, vLLM,
    Ollama, LM Studio and hosted ones. Standard library only. Options:

    base_url     default http://127.0.0.1:8080/v1
    api_key_env  the environment variable holding a key, if one is needed (default OPENAI_API_KEY)
    max_tokens   per response (default 8192)
    """

    name = "openai"

    def __init__(self, model="local", base_url="http://127.0.0.1:8080/v1", api_key_env="OPENAI_API_KEY",
                 max_tokens="8192"):
        super().__init__(model)
        self.base_url, self.key, self.max_tokens = base_url.rstrip("/"), os.environ.get(api_key_env), int(max_tokens)

    def post(self, body: dict) -> dict:
        req = urllib.request.Request(f"{self.base_url}/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"} |
                                     ({"Authorization": f"Bearer {self.key}"} if self.key else {}))
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.load(r)

    def conversation(self, system, user, tools):
        return OpenAIConversation(self, system, user, tools)


class OpenAIConversation(Conversation):
    def __init__(self, p, system, user, tools):
        self.p = p
        self.tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["input_schema"]}} for t in tools]
        self.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def next(self):
        body = {"model": self.p.model, "messages": self.messages, "max_tokens": self.p.max_tokens}
        if self.tools:
            body["tools"] = self.tools
        t0 = time.monotonic()
        r = self.p.post(body)
        choice = r["choices"][0]
        msg = choice["message"]
        self.messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_unparsed": c["function"].get("arguments")}
            calls.append(ToolCall(c["id"], c["function"]["name"], args if isinstance(args, dict) else {}))
        u = r.get("usage") or {}
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        usage = {"input": u.get("prompt_tokens", 0) - cached, "output": u.get("completion_tokens", 0),
                 "cache_read": cached, "cache_write": 0}
        stop = "tool_use" if calls else choice.get("finish_reason", "stop")
        return Turn(msg.get("content") or "", calls, stop, usage, time.monotonic() - t0)

    def reply(self, results):
        for i, text, _ in results:
            self.messages.append({"role": "tool", "tool_call_id": i, "content": text})


PROVIDERS = {"anthropic": AnthropicProvider, "openai": OpenAIProvider}


def load_class(spec: str):
    """module:Class or path/file.py:Class."""
    target, _, cls = spec.rpartition(":")
    if target.endswith(".py"):
        path = Path(target).resolve()
        s = importlib.util.spec_from_file_location(path.stem, path)
        mod = importlib.util.module_from_spec(s)
        s.loader.exec_module(mod)
    else:
        mod = importlib.import_module(target)
    return getattr(mod, cls)


def parse_opts(pairs: list[str] | None) -> dict:
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise SystemExit(f"--opt takes key=value, not {p!r}")
        k, v = p.split("=", 1)
        out[k.strip()] = v
    return out


def make(name: str, model: str | None, opts: dict | None = None) -> Provider:
    cls = PROVIDERS.get(name) or (load_class(name) if ":" in name else None)
    if cls is None:
        raise SystemExit(f"unknown provider {name!r}; choose from {', '.join(PROVIDERS)} or give module:Class")
    kw = dict(opts or {})
    context = kw.pop("context", None)
    if model:
        kw["model"] = model
    p = cls(**kw)
    if context:
        p.context = int(context)
    return p
