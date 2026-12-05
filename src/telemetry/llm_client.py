"""Unified provider adapter: OpenAI, Anthropic, OpenAI-compatible (vLLM/OpenRouter/Together/DeepSeek) + offline mock.

Pure standard library (urllib) so no vendor SDK is required. Every call is:
  budget pre-check -> HTTP call -> exact usage normalisation -> pricing -> immediate telemetry log.
"""
from __future__ import annotations
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from analyzer.tokens import count_tokens
from .budget import BudgetController, BudgetExhaustedError
from .logger import TelemetryLogger, TelemetryRecord
from .pricing import PricingTable, Usage


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any]


@dataclass
class LLMRequest:
    model_id: str
    messages: List[Dict[str, Any]]          # normalised, see below
    system: str = ""
    system_cache: bool = True               # put a cache breakpoint after the system prefix
    tools: Optional[List[Dict[str, Any]]] = None   # [{name, description, parameters(JSON schema)}]
    max_output_tokens: int = 2048
    temperature: float = 0.0
    # telemetry context
    repo_name: str = ""
    unit_id: str = ""
    tier: str = "tier1"
    turn_index: int = 0
    budget_truncated: bool = False
    method_name: str = ""
    rolling_cache: bool = False             # Anthropic: also cache-mark the final message block (multi-turn agents)

# Normalised message formats
#   {"role":"user","content":[{"text":str,"cache":bool}, ...]}        (or content: str)
#   {"role":"assistant","text":str,"tool_calls":[ToolCall,...]}
#   {"role":"tool","tool_call_id":str,"name":str,"content":str}


@dataclass
class LLMResponse:
    text: str
    tool_calls: List[ToolCall]
    usage: Usage
    finish_reason: str
    latency_ms: float
    usd_cost: float = 0.0
    model_id: str = ""
    raw: Any = None


def user_msg(blocks, cache_flags=None) -> Dict[str, Any]:
    if isinstance(blocks, str):
        return {"role": "user", "content": [{"text": blocks, "cache": False}]}
    return {"role": "user", "content": [{"text": t, "cache": bool(c)} for t, c in blocks]}


def _flat(content) -> str:
    return content if isinstance(content, str) else "\n\n".join(b["text"] for b in content)


def estimate_request_tokens(req: LLMRequest) -> int:
    n = count_tokens(req.system)
    for m in req.messages:
        if m["role"] == "user":
            n += count_tokens(_flat(m["content"]))
        elif m["role"] == "assistant":
            n += count_tokens(m.get("text", "")) + sum(count_tokens(json.dumps(tc.arguments)) for tc in m.get("tool_calls", []))
        else:
            n += count_tokens(m.get("content", ""))
    if req.tools:
        n += count_tokens(json.dumps(req.tools))
    return n


# ======================================= adapters =======================================
class ProviderError(RuntimeError):
    pass


def _post(url: str, headers: Dict[str, str], body: Dict[str, Any], timeout: float = 300.0, retries: int = 4) -> Dict[str, Any]:
    data = json.dumps(body).encode()
    last: Optional[Exception] = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            payload = e.read().decode(errors="replace")
            last = ProviderError(f"HTTP {e.code}: {payload[:500]}")
            if e.code not in (408, 409, 429, 500, 502, 503, 504, 529):
                raise last
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = ProviderError(f"network error: {e}")
        time.sleep(min(30, 2 ** attempt))
    raise last  # type: ignore


class OpenAIAdapter:
    """OpenAI chat.completions. Also used for OpenAI-compatible servers (set base_url)."""
    name = "openai"

    def __init__(self, api_key: Optional[str] = None, base_url: str = "https://api.openai.com/v1", compatible: bool = False):
        self.api_key, self.base_url, self.compatible = api_key, base_url.rstrip("/"), compatible
        if compatible:
            self.name = "openai_compatible"

    def _convert(self, req: LLMRequest) -> List[Dict[str, Any]]:
        msgs: List[Dict[str, Any]] = []
        if req.system:
            msgs.append({"role": "system", "content": req.system})
        for m in req.messages:
            if m["role"] == "user":
                msgs.append({"role": "user", "content": _flat(m["content"])})
            elif m["role"] == "assistant":
                d: Dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    d["tool_calls"] = [{"id": tc.id, "type": "function",
                                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}} for tc in m["tool_calls"]]
                msgs.append(d)
            else:
                msgs.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return msgs

    def call(self, req: LLMRequest) -> Tuple[str, List[ToolCall], Usage, str, Any]:
        body: Dict[str, Any] = {"model": req.model_id, "messages": self._convert(req), "temperature": req.temperature}
        # newer OpenAI models want max_completion_tokens; compatible servers still use max_tokens
        body["max_tokens" if self.compatible else "max_completion_tokens"] = req.max_output_tokens
        if req.tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                               "parameters": t["parameters"]}} for t in req.tools]
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = _post(f"{self.base_url}/chat/completions", headers, body)
        ch = data["choices"][0]
        msg = ch["message"]
        tcs = [ToolCall(t["id"], t["function"]["name"], _safe_json(t["function"].get("arguments", "{}")))
               for t in (msg.get("tool_calls") or [])]
        return (msg.get("content") or ""), tcs, self.normalise_usage(data.get("usage") or {}), ch.get("finish_reason") or "", data

    @staticmethod
    def normalise_usage(u: Dict[str, Any]) -> Usage:
        prompt = int(u.get("prompt_tokens", 0) or 0)
        out = int(u.get("completion_tokens", 0) or 0)
        cached = 0
        details = u.get("prompt_tokens_details") or {}
        if isinstance(details, dict) and details.get("cached_tokens") is not None:
            cached = int(details["cached_tokens"] or 0)
        elif u.get("prompt_cache_hit_tokens") is not None:      # DeepSeek
            cached = int(u["prompt_cache_hit_tokens"] or 0)
        elif u.get("cached_tokens") is not None:
            cached = int(u["cached_tokens"] or 0)
        cached = min(cached, prompt)
        return Usage(uncached_input=prompt - cached, cache_read=cached, cache_write=0, output=out)


class AnthropicAdapter:
    name = "anthropic"

    def __init__(self, api_key: Optional[str] = None, base_url: str = "https://api.anthropic.com/v1"):
        self.api_key, self.base_url = api_key, base_url.rstrip("/")

    def _convert(self, req: LLMRequest):
        system = None
        if req.system:
            blk: Dict[str, Any] = {"type": "text", "text": req.system}
            if req.system_cache:
                blk["cache_control"] = {"type": "ephemeral"}
            system = [blk]
        msgs: List[Dict[str, Any]] = []
        for m in req.messages:
            if m["role"] == "user":
                content = m["content"]
                if isinstance(content, str):
                    content = [{"text": content, "cache": False}]
                blocks = []
                for b in content:
                    d: Dict[str, Any] = {"type": "text", "text": b["text"]}
                    if b.get("cache"):
                        d["cache_control"] = {"type": "ephemeral"}
                    blocks.append(d)
                msgs.append({"role": "user", "content": blocks})
            elif m["role"] == "assistant":
                blocks = []
                if m.get("text"):
                    blocks.append({"type": "text", "text": m["text"]})
                for tc in m.get("tool_calls", []):
                    blocks.append({"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.arguments})
                msgs.append({"role": "assistant", "content": blocks})
            else:  # tool result -> user turn; merge consecutive results
                blk = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if msgs and msgs[-1]["role"] == "user" and isinstance(msgs[-1]["content"], list) and \
                        msgs[-1]["content"] and msgs[-1]["content"][0].get("type") == "tool_result":
                    msgs[-1]["content"].append(blk)
                else:
                    msgs.append({"role": "user", "content": [blk]})
        if req.rolling_cache and msgs and isinstance(msgs[-1]["content"], list) and msgs[-1]["content"]:
            msgs[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        return system, msgs

    def call(self, req: LLMRequest):
        system, msgs = self._convert(req)
        body: Dict[str, Any] = {"model": req.model_id, "max_tokens": req.max_output_tokens, "messages": msgs,
                                "temperature": req.temperature}
        if system:
            body["system"] = system
        if req.tools:
            body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in req.tools]
        headers = {"x-api-key": self.api_key or "", "anthropic-version": "2023-06-01"}
        data = _post(f"{self.base_url}/messages", headers, body)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        tcs = [ToolCall(b["id"], b["name"], b.get("input") or {}) for b in data.get("content", []) if b.get("type") == "tool_use"]
        return text, tcs, self.normalise_usage(data.get("usage") or {}), data.get("stop_reason") or "", data

    @staticmethod
    def normalise_usage(u: Dict[str, Any]) -> Usage:
        # Anthropic reports input_tokens EXCLUDING cache reads/writes
        return Usage(uncached_input=int(u.get("input_tokens", 0) or 0),
                     cache_read=int(u.get("cache_read_input_tokens", 0) or 0),
                     cache_write=int(u.get("cache_creation_input_tokens", 0) or 0),
                     output=int(u.get("output_tokens", 0) or 0))


class MockAdapter:
    """Offline simulator for dry runs and tests. Usage numbers are SIMULATED (flagged in telemetry).

    responder(req) -> str | (str, [ToolCall]).  Prefix caching is simulated per (model, prefix) so the
    plumbing for cache-read/write accounting can be exercised end to end.
    """
    name = "mock"
    simulated = True

    def __init__(self, responder: Callable[[LLMRequest], Any], cache_min_tokens: int = 0):
        self.responder, self.cache_min = responder, cache_min_tokens
        self._seen: Dict[Tuple[str, str], bool] = {}

    def call(self, req: LLMRequest):
        r = self.responder(req)
        text, tcs = (r, []) if isinstance(r, str) else r
        total_in = estimate_request_tokens(req)
        prefix = req.system
        if req.messages and req.messages[0]["role"] == "user" and not isinstance(req.messages[0]["content"], str):
            prefix += "".join(b["text"] for b in req.messages[0]["content"] if b.get("cache"))
        ptoks = count_tokens(prefix)
        key = (req.model_id, prefix)
        read = write = 0
        if ptoks >= self.cache_min and ptoks > 0:
            if self._seen.get(key):
                read = min(ptoks, total_in)
            else:
                write = min(ptoks, total_in)
                self._seen[key] = True
        usage = Usage(uncached_input=total_in - read - write, cache_read=read, cache_write=write,
                      output=min(req.max_output_tokens, count_tokens(text) + sum(5 for _ in tcs)))
        return text, tcs, usage, ("tool_use" if tcs else "stop"), None


# ======================================= client =======================================
class LLMClient:
    def __init__(self, pricing: PricingTable, logger: TelemetryLogger, budget: Optional[BudgetController] = None,
                 adapters: Optional[Dict[str, Any]] = None, model_providers: Optional[Dict[str, str]] = None):
        self.pricing, self.logger, self.budget = pricing, logger, budget
        self.adapters = adapters or default_adapters()
        self.model_providers = model_providers or {}

    def with_budget(self, budget: Optional[BudgetController]) -> "LLMClient":
        return LLMClient(self.pricing, self.logger, budget, self.adapters, self.model_providers)

    def _adapter_for(self, model_id: str):
        prov = self.model_providers.get(model_id) or self.pricing.get(model_id).provider
        if prov not in self.adapters:
            raise ProviderError(f"no adapter configured for provider '{prov}' (model {model_id})")
        return prov, self.adapters[prov]

    def complete(self, req: LLMRequest) -> LLMResponse:
        price = self.pricing.get(req.model_id)
        prov, adapter = self._adapter_for(req.model_id)
        if self.budget is not None:
            req.max_output_tokens = self.budget.clamp_output(req.max_output_tokens)
        est_in = estimate_request_tokens(req)
        if self.budget is not None:
            self.budget.check_before_call(est_in, req.max_output_tokens, price)   # may raise BudgetExhaustedError
        t0 = time.time()
        err = ""
        try:
            text, tcs, usage, finish, raw = adapter.call(req)
        except Exception as e:  # log failed attempt (no billed tokens known) then re-raise
            self.logger.log(TelemetryRecord(method_name=req.method_name, repo_name=req.repo_name, unit_id=req.unit_id,
                                            tier=req.tier, model_id=req.model_id, provider=prov, turn_index=req.turn_index,
                                            latency_ms=(time.time() - t0) * 1000, budget_truncated=req.budget_truncated,
                                            finish_reason="error", offline_est_input_tokens=est_in, error=str(e)[:500],
                                            simulated=(prov == "mock" or getattr(adapter, "simulated", False))))
            raise
        latency = (time.time() - t0) * 1000
        usd = price.cost(usage)
        self.logger.log(TelemetryRecord(
            method_name=req.method_name, repo_name=req.repo_name, unit_id=req.unit_id, tier=req.tier,
            model_id=req.model_id, provider=prov, turn_index=req.turn_index,
            billed_uncached_input_tokens=usage.uncached_input, billed_cache_read_tokens=usage.cache_read,
            billed_cache_write_tokens=usage.cache_write, billed_output_tokens=usage.output, usd_cost=usd,
            effective_cost_equivalent_tokens=price.effective_tokens(usage), latency_ms=latency,
            budget_truncated=req.budget_truncated, finish_reason=finish, offline_est_input_tokens=est_in,
            offline_est_output_tokens=count_tokens(text),
            simulated=(prov == "mock" or getattr(adapter, "simulated", False))))
        if self.budget is not None:
            self.budget.record(usd, usage.total)
        return LLMResponse(text, tcs, usage, finish, latency, usd, req.model_id, raw)


def _safe_json(s: str) -> Dict[str, Any]:
    try:
        v = json.loads(s or "{}")
        return v if isinstance(v, dict) else {"value": v}
    except Exception:
        return {"_raw": s}


def default_adapters() -> Dict[str, Any]:
    ad: Dict[str, Any] = {}
    ad["openai"] = OpenAIAdapter(os.environ.get("OPENAI_API_KEY"), os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    ad["anthropic"] = AnthropicAdapter(os.environ.get("ANTHROPIC_API_KEY"), os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1"))
    ad["openai_compatible"] = OpenAIAdapter(os.environ.get("OPENAI_COMPAT_API_KEY"),
                                            os.environ.get("OPENAI_COMPAT_BASE_URL", "http://localhost:8000/v1"), compatible=True)
    return ad
