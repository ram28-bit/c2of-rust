"""Cache-aware cost model. Rates are USD per 1M tokens and live in config/pricing.yaml."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, Optional

import yaml


@dataclass(frozen=True)
class Usage:
    uncached_input: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0

    @property
    def total(self) -> int:
        return self.uncached_input + self.cache_read + self.cache_write + self.output

    @property
    def total_input(self) -> int:
        return self.uncached_input + self.cache_read + self.cache_write


@dataclass(frozen=True)
class ModelPrice:
    model_id: str
    provider: str
    tier: str
    uncached_input_per_1m: float
    cache_read_per_1m: float
    cache_write_per_1m: float
    output_per_1m: float

    def cost(self, u: Usage) -> float:
        return (u.uncached_input * self.uncached_input_per_1m + u.cache_read * self.cache_read_per_1m
                + u.cache_write * self.cache_write_per_1m + u.output * self.output_per_1m) / 1e6

    def effective_tokens(self, u: Usage) -> float:
        """Cache-adjusted tokens expressed in 'uncached input token equivalents'.

        Each token class is weighted by (its price / uncached-input price), so a cache read at 10% of
        the input price counts as 0.1 tokens and an output token at 5x counts as 5 tokens. Comparing this
        with raw token counts shows how caching and the output premium change cost conclusions.
        """
        base = self.uncached_input_per_1m or 1.0
        return (u.uncached_input + u.cache_read * self.cache_read_per_1m / base
                + u.cache_write * self.cache_write_per_1m / base + u.output * self.output_per_1m / base)


class PricingTable:
    def __init__(self, models: Dict[str, ModelPrice]):
        self.models = models

    @classmethod
    def from_yaml(cls, path: str) -> "PricingTable":
        with open(path) as fh:
            raw = yaml.safe_load(fh) or {}
        models = {}
        for mid, v in (raw.get("models") or {}).items():
            models[mid] = ModelPrice(mid, v.get("provider", "openai_compatible"), v.get("tier", ""),
                                     float(v["uncached_input_per_1m"]), float(v.get("cache_read_per_1m", v["uncached_input_per_1m"])),
                                     float(v.get("cache_write_per_1m", v["uncached_input_per_1m"])), float(v["output_per_1m"]))
        return cls(models)

    def get(self, model_id: str) -> ModelPrice:
        if model_id not in self.models:
            raise KeyError(f"model '{model_id}' missing from pricing table; add it to config/pricing.yaml")
        return self.models[model_id]

    def cost(self, model_id: str, usage: Usage) -> float:
        return self.get(model_id).cost(usage)

    def effective_tokens(self, model_id: str, usage: Usage) -> float:
        return self.get(model_id).effective_tokens(usage)
