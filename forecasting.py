"""Forecasting pipeline: question -> (probability forecast, rationale).

Method (superforecaster-style, base-rate first):
  1. Build a structured prompt from the question's title, background
     (description), resolution criteria and fine print.
  2. Ask an LLM (OpenAI-compatible chat API) for calibrated estimates:
       binary          -> a single probability
       multiple_choice -> a probability per option
       numeric/discrete/date -> percentiles 10/25/50/75/90
     The prompt forces base-rate reasoning before case-specific evidence
     and asks for a short written rationale (posted as the required
     private comment on Metaculus).
  3. Repeat N times and aggregate by median (stabilises the estimate).
  4. Convert to the exact Metaculus API payload; numeric percentiles are
     turned into a 201-point CDF over the question's own scaling grid.

If no LLM key is configured, a deterministic heuristic fallback produces
base-rate-only forecasts so the whole pipeline can be dry-run end to end.
The fallback is weak by design -- set an LLM key for real runs.
"""

from __future__ import annotations

import json
import math
import os
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import requests

PERCENTILES = (10, 25, 50, 75, 90)


# --------------------------------------------------------------------------
# Result container
# --------------------------------------------------------------------------
@dataclass
class ForecastResult:
    question_type: str
    rationale: str
    probability: Optional[float] = None                 # binary: P(yes) 0..1
    per_option: Optional[dict[str, float]] = None       # multiple choice
    percentiles: Optional[dict[int, float]] = None      # numeric/date values
    raw_samples: list = field(default_factory=list)


# --------------------------------------------------------------------------
# LLM backend (OpenAI-compatible: OpenAI, OpenRouter, ...)
# --------------------------------------------------------------------------
class LLMForecaster:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        model: str = "gpt-4o",
        temperature: float = 0.3,
        timeout: int = 120,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.timeout = timeout

    def complete_json(self, prompt: str) -> dict:
        resp = requests.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "temperature": self.temperature,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a careful superforecaster. You always reason "
                            "from base rates first, then adjust for case-specific "
                            "evidence, and you avoid overconfidence. You reply "
                            "with a single JSON object only."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(f"LLM call failed {resp.status_code}: {resp.text[:400]}")
        content = resp.json()["choices"][0]["message"]["content"]
        return json.loads(content)


# --------------------------------------------------------------------------
# Prompt construction
# --------------------------------------------------------------------------
def _question_context(question: dict) -> str:
    parts = [f"Title: {question.get('title', '')}"]
    if question.get("description"):
        parts.append(f"Background:\n{question['description']}")
    if question.get("resolution_criteria"):
        parts.append(f"Resolution criteria:\n{question['resolution_criteria']}")
    if question.get("fine_print"):
        parts.append(f"Fine print:\n{question['fine_print']}")
    parts.append(
        f"Forecast window: opens {question.get('open_time')}, "
        f"closes {question.get('scheduled_close_time')}. "
        f"The event usually resolves around {question.get('scheduled_resolve_time')}."
    )
    return "\n\n".join(parts)


def build_prompt(question: dict) -> str:
    ctx = _question_context(question)
    qtype = question["type"]
    common = (
        "Think step by step, in this order:\n"
        "1. BASE RATE: how often do events like this happen in general, "
        "ignoring the specifics of this case?\n"
        "2. EVIDENCE: what specific, checkable facts about this case push "
        "the probability up or down from the base rate?\n"
        "3. ESTIMATE: give your final calibrated estimate. Do not be more "
        "confident than the evidence warrants; probabilities below 2% or "
        "above 98% need exceptional justification.\n"
    )
    if qtype == "binary":
        return (
            f"{ctx}\n\n{common}\n"
            'Reply with JSON: {"probability": <0-100 number>, '
            '"rationale": "<3-6 sentences covering base rate, key evidence, '
            'and why the final number is what it is>"}'
        )
    if qtype == "multiple_choice":
        options = question.get("options") or []
        return (
            f"{ctx}\n\nOptions: {json.dumps(options, ensure_ascii=False)}\n\n{common}\n"
            "Assign a probability to EVERY option; they should sum to ~100.\n"
            'Reply with JSON: {"probabilities": {"<option label>": <0-100>, ...}, '
            '"rationale": "<3-6 sentences>"}'
        )
    # numeric / discrete / date
    scaling = question.get("scaling") or {}
    unit = question.get("unit") or ""
    if qtype == "date":
        lo = _fmt_ts(scaling.get("range_min"))
        hi = _fmt_ts(scaling.get("range_max"))
        rng = f"The date will fall between {lo} and {hi}."
        fmt = 'each percentile as an ISO date string like "2027-03-15"'
    else:
        rng = (
            f"Values are bounded by the range "
            f"[{scaling.get('range_min')}, {scaling.get('range_max')}] {unit}."
        )
        fmt = "each percentile as a number"
    return (
        f"{ctx}\n\n{rng}\n\n{common}\n"
        "Instead of a single probability, give percentiles of the outcome "
        "distribution: the value you are 10%, 25%, 50%, 75% and 90% sure "
        "the outcome will be at or below.\n"
        f'Reply with JSON: {{"percentiles": {{"10": <v>, "25": <v>, "50": <v>, '
        f'"75": <v>, "90": <v>}}, "rationale": "<3-6 sentences>"}}, with {fmt}.'
    )


def _fmt_ts(ts) -> str:
    if ts is None:
        return "?"
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError):
        return str(ts)


# --------------------------------------------------------------------------
# Heuristic fallback (no LLM key): base-rate-only, for dry runs / plumbing
# --------------------------------------------------------------------------
def heuristic_forecast(question: dict) -> ForecastResult:
    qtype = question["type"]
    note = "Heuristic fallback (no LLM key configured): base-rate-only estimate."
    if qtype == "binary":
        return ForecastResult(qtype, note, probability=0.5)
    if qtype == "multiple_choice":
        options = question.get("options") or []
        if not options:
            return ForecastResult(qtype, note + " No options found; skipped.")
        p = 1.0 / len(options)
        return ForecastResult(qtype, note, per_option={o: p for o in options})
    scaling = question.get("scaling") or {}
    lo, hi = scaling.get("range_min"), scaling.get("range_max")
    if lo is None or hi is None:
        return ForecastResult(qtype, note + " No scaling range; skipped.")
    pct = {p: lo + (hi - lo) * (p / 100.0) for p in PERCENTILES}
    return ForecastResult(qtype, note, percentiles=pct)


# --------------------------------------------------------------------------
# Main entry: forecast one question (multi-sample median when using an LLM)
# --------------------------------------------------------------------------
def forecast_question(
    question: dict,
    llm: Optional[LLMForecaster],
    num_runs: int = 3,
) -> ForecastResult:
    if llm is None:
        return heuristic_forecast(question)

    prompt = build_prompt(question)
    qtype = question["type"]
    samples: list[ForecastResult] = []
    rationales: list[str] = []
    for _ in range(max(1, num_runs)):
        out = llm.complete_json(prompt)
        rationales.append(str(out.get("rationale", "")).strip())
        if qtype == "binary":
            samples.append(
                ForecastResult(qtype, "", probability=_clamp01(float(out["probability"]) / 100.0))
            )
        elif qtype == "multiple_choice":
            probs = {
                str(k): max(0.0, float(v) / 100.0)
                for k, v in (out.get("probabilities") or {}).items()
            }
            samples.append(ForecastResult(qtype, "", per_option=probs))
        else:
            raw = out.get("percentiles") or {}
            pct: dict[int, float] = {}
            for p in PERCENTILES:
                v = raw.get(str(p), raw.get(p))
                if v is None:
                    continue
                pct[p] = _to_value(v, qtype)
            samples.append(ForecastResult(qtype, "", percentiles=pct))
    result = _aggregate(samples, qtype)
    result.rationale = rationales[0] if rationales else ""
    result.raw_samples = [
        (s.probability, s.per_option, s.percentiles) for s in samples
    ]
    return result


def _to_value(v, qtype: str) -> float:
    if qtype == "date" and isinstance(v, str):
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return float(v)


def _clamp01(x: float) -> float:
    return min(0.99, max(0.01, x))


def _aggregate(samples: list[ForecastResult], qtype: str) -> ForecastResult:
    if qtype == "binary":
        med = statistics.median(s.probability for s in samples)
        return ForecastResult(qtype, "", probability=_clamp01(med))
    if qtype == "multiple_choice":
        keys: set[str] = set()
        for s in samples:
            keys.update((s.per_option or {}).keys())
        per = {}
        for k in keys:
            vals = [(s.per_option or {}).get(k, 0.0) for s in samples]
            per[k] = statistics.median(vals)
        return ForecastResult(qtype, "", per_option=_normalize_mc(per))
    pct: dict[int, float] = {}
    for p in PERCENTILES:
        vals = [(s.percentiles or {}).get(p) for s in samples]
        vals = [v for v in vals if v is not None]
        if vals:
            pct[p] = statistics.median(vals)
    # enforce non-decreasing percentiles
    last = -math.inf
    for p in PERCENTILES:
        if p in pct:
            pct[p] = max(pct[p], last)
            last = pct[p]
    return ForecastResult(qtype, "", percentiles=pct)


def _normalize_mc(per: dict[str, float]) -> dict[str, float]:
    if not per:
        return per
    per = {k: max(0.01, v) for k, v in per.items()}
    total = sum(per.values())
    return {k: v / total for k, v in per.items()}


# --------------------------------------------------------------------------
# Payload building (formats verified against the official bot template)
# --------------------------------------------------------------------------
def percentiles_to_cdf(
    percentiles: dict[int, float], grid: list[float]
) -> list[float]:
    """Interpolate a CDF over the question's own scaling grid (201 points).

    `grid` is scaling.continuous_range from the API, so no log/linear
    scaling math is needed here -- percentiles are in the same value space.
    (Date questions return the grid as ISO strings; they are coerced to
    epoch seconds, matching how date percentiles are produced.)
    """
    grid = [_to_value(x, "date") if isinstance(x, str) else float(x) for x in grid]
    pts = sorted((v, p / 100.0) for p, v in percentiles.items())
    if not pts:
        raise ValueError("No percentiles to convert.")
    cdf: list[float] = []
    for x in grid:
        if x <= pts[0][0]:
            # below the lowest percentile: scale down towards 0
            v0, p0 = pts[0]
            cdf.append(p0 * 0.25 if x < v0 else p0)
        elif x >= pts[-1][0]:
            v1, p1 = pts[-1]
            cdf.append(p1 + (1 - p1) * 0.75 if x > v1 else p1)
        else:
            for (va, pa), (vb, pb) in zip(pts, pts[1:]):
                if va <= x <= vb:
                    t = 0.0 if vb == va else (x - va) / (vb - va)
                    cdf.append(pa + t * (pb - pa))
                    break
    # enforce monotonic, clamp to [0, 1]
    out, last = [], 0.0
    for v in cdf:
        last = max(last, min(1.0, max(0.0, v)))
        out.append(last)
    return out


def build_payload(question: dict, result: ForecastResult) -> Optional[dict]:
    """Return the forecast payload dict, or None if the forecast is unusable."""
    qtype = question["type"]
    if qtype == "binary":
        if result.probability is None:
            return None
        return {
            "probability_yes": result.probability,
            "probability_yes_per_category": None,
            "continuous_cdf": None,
        }
    if qtype == "multiple_choice":
        if not result.per_option:
            return None
        return {
            "probability_yes": None,
            "probability_yes_per_category": result.per_option,
            "continuous_cdf": None,
        }
    # numeric / discrete / date -> continuous CDF over the scaling grid
    scaling = question.get("scaling") or {}
    grid = scaling.get("continuous_range")
    if not grid or not result.percentiles:
        return None
    return {
        "probability_yes": None,
        "probability_yes_per_category": None,
        "continuous_cdf": percentiles_to_cdf(result.percentiles, grid),
    }


def load_llm_from_env() -> Optional[LLMForecaster]:
    """LLM config from environment (.env is loaded by main.py):
    LLM_API_KEY (or OPENAI_API_KEY / OPENROUTER_API_KEY),
    LLM_BASE_URL (default OpenAI), LLM_MODEL (default gpt-4o)."""
    key = (
        os.environ.get("LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("OPENROUTER_API_KEY")
    )
    if not key:
        return None
    base = os.environ.get("LLM_BASE_URL")
    if not base and os.environ.get("OPENROUTER_API_KEY") and not os.environ.get("LLM_API_KEY"):
        base = "https://openrouter.ai/api/v1"
    return LLMForecaster(
        api_key=key,
        base_url=base or "https://api.openai.com/v1",
        model=os.environ.get("LLM_MODEL", "gpt-4o"),
    )
