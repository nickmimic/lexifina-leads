"""LLM wrapper: structured output, usage capture, one retry, optional batch tier.

Provider-agnostic. `config/settings.json -> llm.presets` holds a preset per vendor, chosen
by `LEXIFINA_LLM` (anthropic | deepseek). Both are reached through the `anthropic` SDK,
because DeepSeek publishes an Anthropic-compatible endpoint at
https://api.deepseek.com/anthropic (verified live 2026-12-10).

Verified live on 2026-12-10:
  Anthropic: messages.parse(..., output_format=Pydantic) -> .parsed_output  (native structured output)
  DeepSeek : messages.create(...) returns text and usage normally, but `output_format` is
             accepted and ignored (parsed_output is None), so structured mode falls back to
             prompting for JSON and validating it with pydantic.
  Usage fields: input_tokens, output_tokens, cache_read_input_tokens,
                cache_creation_input_tokens (DeepSeek reports cache_read too).
  Batches exist only on Anthropic; asking for one on another vendor raises.
"""
from __future__ import annotations

import json
import re
import time

import anthropic
from pydantic import BaseModel, ValidationError

from . import config, cost

SYSTEM_L1 = (
    "You judge whether a specific defective subdivision of a US statute or regulation is "
    "actually applied or discussed in a passage from a court opinion. "
    "Use only the passage given. Do not use outside knowledge of the case."
)

SYSTEM_L2 = (
    "You are helping a lawyer triage leads for human review. You are given a defect that "
    "Lexifina's analysis reports in a US statute or regulation, and the text of one court "
    "opinion that cites that provision. Judge how much the defect could have mattered to the "
    "outcome. Use only the opinion text for facts about the case: the court, date, parties and "
    "holding must come from that text, and if the text does not say something, say so rather "
    "than guessing. You are not deciding whether any verdict was wrong; you are rating whether "
    "this is worth a human's time. Evidence quotes must be copied word for word from the "
    "opinion, each under 25 words."
)

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def json_instruction(schema: type[BaseModel]) -> str:
    """The tail of a prompt telling a model to answer in exactly this JSON shape."""
    s = schema.model_json_schema()
    props = s.get("properties", {})
    fields = []
    for name, spec in props.items():
        t = spec.get("type") or spec.get("anyOf") or spec.get("enum") or "value"
        if isinstance(t, list):
            t = " | ".join(str(x.get("type", x.get("enum", x))) if isinstance(x, dict) else str(x)
                           for x in t)
        if spec.get("enum"):
            t = " | ".join(f'"{v}"' for v in spec["enum"])
        desc = spec.get("description", "")
        fields.append(f'  "{name}": {t}' + (f"  // {desc}" if desc else ""))
    required = s.get("required", [])
    return (
        "\n\nReply with ONE JSON object and nothing else — no prose, no code fence. "
        "The object must have exactly these keys:\n{\n" + ",\n".join(fields) + "\n}\n"
        f"Every key is required ({', '.join(required)})."
    )


def extract_json(text: str) -> str:
    """Pull the first balanced JSON object out of a model reply."""
    if not text:
        return ""
    m = _FENCE.search(text)
    if m:
        text = m.group(1)
    start = text.find("{")
    if start < 0:
        return text.strip()
    depth = 0
    in_str = False
    esc = False
    for i, ch in enumerate(text[start:], start):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start: i + 1]
    return text[start:].strip()


class LLMClient:
    def __init__(self, *, stage: str = "triage", run_id: str | None = None,
                 verbose: bool = True, provider: str | None = None):
        self.settings = config.llm_settings(provider)
        key_env = self.settings.get("api_key_env", "ANTHROPIC_API_KEY")
        import os

        key = os.environ.get(key_env)
        if not key:
            raise RuntimeError(
                f"{key_env} is not set; put it in .env (provider is "
                f"{self.settings['provider']!r})")
        base_url = self.settings.get("base_url") or None
        self.client = anthropic.Anthropic(api_key=key, base_url=base_url)
        self.provider = self.settings["provider"]
        self.mode = self.settings.get("structured_mode", "auto")
        self.supports_batch = bool(self.settings.get("supports_batch"))
        self.stage = stage
        self.run_id = run_id
        self.verbose = verbose
        self.spent_usd = 0.0
        self.calls = 0

    @property
    def tier1_model(self) -> str:
        return self.settings["tier1_model"]

    @property
    def tier2_model(self) -> str:
        return self.settings["tier2_model"]

    # ------------------------------------------------------------------ single
    def structured(self, model: str, system: str, user: str, schema: type[BaseModel],
                   *, max_tokens: int | None = None) -> tuple[BaseModel | None, dict]:
        """One structured call, retried once if the reply is not valid JSON for `schema`."""
        max_tokens = max_tokens or (
            self.settings["tier2_max_tokens"] if schema.__name__ == "TriageL2"
            else self.settings["tier1_max_tokens"])
        last_err = ""

        for attempt in range(2):
            # on the retry, spell out the exact shape and demand bare JSON
            prompt = user if (attempt == 0 and self.mode == "native") else (
                user + json_instruction(schema) if self.mode != "native" else
                user + "\n\nReturn only valid JSON for the requested fields.")
            try:
                if self.mode == "native":
                    msg = self.client.messages.parse(
                        model=model, max_tokens=max_tokens, system=system,
                        messages=[{"role": "user", "content": prompt}], output_format=schema)
                    text = "".join(b.text for b in msg.content if getattr(b, "text", None))
                else:
                    msg = self.client.messages.create(
                        model=model, max_tokens=max_tokens, system=system,
                        messages=[{"role": "user", "content": prompt}])
                    text = "".join(b.text for b in msg.content if getattr(b, "text", None))
            except Exception as exc:
                # auth, quota, unsupported parameter: surface it, do not retry blindly
                raise RuntimeError(f"{self.provider} call failed: {str(exc)[:300]}") from exc

            # Record the spend before parsing: a reply we cannot parse was still paid for,
            # and the cost panel must not under-report it.
            uid, usd = cost.record(self.stage, model, msg.usage,
                                   request_id=getattr(msg, "id", None), run_id=self.run_id)
            self.spent_usd += usd
            self.calls += 1
            info = {"usage_id": uid, "usd": usd, "usage": cost.normalise_usage(msg.usage),
                    "request_id": getattr(msg, "id", None)}

            try:
                if self.mode == "native":
                    parsed = msg.parsed_output
                    if parsed is None:
                        parsed = schema.model_validate_json(extract_json(text))
                else:
                    parsed = schema.model_validate_json(extract_json(text))
                return parsed, info
            except (ValidationError, json.JSONDecodeError) as exc:
                last_err = str(exc)[:400]
                info["error"] = last_err
                if not text.strip():
                    # an empty reply usually means the thinking budget ate max_tokens
                    finish = getattr(msg, "stop_reason", None)
                    max_tokens = min(max_tokens * 2, 8000)
                    if self.verbose:
                        print(f"    empty reply (stop_reason={finish}); "
                              f"retrying with max_tokens={max_tokens}")
                elif self.verbose:
                    print(f"    invalid JSON ({last_err[:100]}); retrying once")
                time.sleep(1.0)

        return None, {**info, "error": last_err}

    # ------------------------------------------------------------------- batch
    def batch_submit(self, model: str, items: list[dict], schema: type[BaseModel],
                     *, max_tokens: int | None = None) -> str:
        if not self.supports_batch:
            raise RuntimeError(
                f"the {self.provider!r} endpoint has no Message Batches API; "
                f"run without --batch (or set LEXIFINA_LLM=anthropic)")
        max_tokens = max_tokens or self.settings["tier2_max_tokens"]
        schema_json = schema.model_json_schema()
        requests = [{
            "custom_id": it["custom_id"],
            "params": {
                "model": model,
                "max_tokens": max_tokens,
                "system": it["system"],
                "messages": [{"role": "user", "content": it["user"]}],
                "output_config": {"format": {"type": "json_schema", "schema": schema_json}},
            },
        } for it in items]
        return self.client.messages.batches.create(requests=requests).id

    def batch_wait(self, batch_id: str, *, poll: float = 20.0, timeout: float = 3600.0) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            b = self.client.messages.batches.retrieve(batch_id)
            if b.processing_status == "ended":
                return {"batch_id": batch_id, "status": "ended",
                        "counts": getattr(b, "request_counts", None)}
            if self.verbose:
                print(f"    batch {batch_id}: {b.processing_status} ...")
            time.sleep(poll)
        return {"batch_id": batch_id, "status": "timeout"}

    def batch_results(self, batch_id: str, schema: type[BaseModel]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for entry in self.client.messages.batches.results(batch_id):
            cid = entry.custom_id
            res = entry.result
            if getattr(res, "type", None) != "succeeded":
                out[cid] = {"error": f"{getattr(res, 'type', 'unknown')}"}
                continue
            msg = res.message
            uid, usd = cost.record(self.stage, msg.model, msg.usage, batch=True,
                                   request_id=getattr(msg, "id", None), run_id=self.run_id)
            self.spent_usd += usd
            text = "".join(b.text for b in msg.content if getattr(b, "text", None))
            try:
                out[cid] = {"parsed": schema.model_validate_json(extract_json(text)),
                            "usage_id": uid, "usd": usd}
            except (ValidationError, json.JSONDecodeError) as exc:
                out[cid] = {"error": str(exc)[:300], "usage_id": uid, "usd": usd}
        return out


# backward-compatible name
ClaudeClient = LLMClient
