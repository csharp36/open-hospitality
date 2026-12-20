"""LLM provider port, Gemini adapter, and numeric grounding verifier (OH-21).

Design invariants:
- Computed-only numbers: LLMs receive frozen, disclosure-safe JSON facts computed
  by Python (`Decimal`) USALI engines and never invent numbers.
- `verify_grounding` scans generated prose for currency (`$1,234.56`, `$12.3k`),
  percentage (`86.4%`, `12%`), and DSCR multiplier (`1.58x`) tokens and verifies
  each against computed numbers present in `facts`.
- Zero heavy dependencies: `GeminiLLMProvider` talks to Google's Generative
  Language REST API via the existing `httpx` client, passing the API key solely
  in the `x-goog-api-key` request header (never in URL query strings so it never
  leaks into proxy or application logs).
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, runtime_checkable

import httpx

from usali.config import Settings


class LLMProviderError(RuntimeError):
    """Raised when a live LLM call fails, times out, or returns an empty response."""


@dataclass(frozen=True)
class LLMResult:
    """One text completion produced by an `LLMProvider`."""

    text: str
    provider: str
    model: str


@runtime_checkable
class LLMProvider(Protocol):
    """Port for prose synthesis over pre-computed, disclosure-safe USALI facts."""

    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def is_live(self) -> bool: ...

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        max_tokens: int = 900,
    ) -> LLMResult: ...


class DeterministicFallbackProvider:
    """In-process sentinel provider: zero outbound HTTP calls.

    Callers check `is_live` (or empty `LLMResult.text`) and render prose using the
    deterministic executive composer over computed Python facts.
    """

    @property
    def provider_name(self) -> str:
        return "deterministic"

    @property
    def model_name(self) -> str:
        return "deterministic-v1"

    @property
    def is_live(self) -> bool:
        return False

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        max_tokens: int = 900,
    ) -> LLMResult:
        _ = (system_prompt, user_prompt, temperature, max_tokens)
        return LLMResult(
            text="",
            provider=self.provider_name,
            model=self.model_name,
        )


_DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
_DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class GeminiLLMProvider:
    """Google Gemini API adapter over `httpx`.

    Defaults to the Gemini Developer API
    (`https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`),
    which accepts both `AIza...` and `AQ....` API keys. If `base_url` is
    explicitly pointed at `aiplatform.googleapis.com`, routes to the Vertex AI
    Express Mode path (`/v1/publishers/google/models/{model}:generateContent`).
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str = _DEFAULT_GEMINI_MODEL,
        base_url: str = _DEFAULT_GEMINI_BASE_URL,
        timeout_seconds: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        clean_key = api_key.strip()
        if not clean_key:
            raise ValueError("GeminiLLMProvider requires a non-empty api_key")
        self._api_key = clean_key
        self._model = model.strip() or _DEFAULT_GEMINI_MODEL
        self._base_url = (base_url.strip() or _DEFAULT_GEMINI_BASE_URL).rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def provider_name(self) -> str:
        return "gemini"

    @property
    def model_name(self) -> str:
        return self._model

    @property
    def is_live(self) -> bool:
        return True

    def _endpoint_url(self) -> str:
        if "aiplatform.googleapis.com" in self._base_url:
            return f"{self._base_url}/v1/publishers/google/models/{self._model}:generateContent"
        return f"{self._base_url}/v1beta/models/{self._model}:generateContent"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.2,
        max_tokens: int = 900,
    ) -> LLMResult:
        url = self._endpoint_url()
        headers = {
            "x-goog-api-key": self._api_key,
            "Content-Type": "application/json",
        }
        payload: dict[str, object] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        try:
            with httpx.Client(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMProviderError(
                f"Gemini request timed out after {self._timeout_seconds:.0f}s"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"Gemini HTTP transport error ({exc.__class__.__name__})"
            ) from exc

        if not (200 <= response.status_code < 300):
            detail = ""
            try:
                err_body: Any = response.json()
                if isinstance(err_body, dict):
                    err_obj = err_body.get("error")
                    if isinstance(err_obj, dict):
                        msg = err_obj.get("message")
                        if isinstance(msg, str) and msg.strip():
                            detail = f": {msg.strip()[:200]}"
            except ValueError:
                pass
            raise LLMProviderError(f"Gemini API returned HTTP {response.status_code}{detail}")

        try:
            body: Any = response.json()
        except ValueError as exc:
            raise LLMProviderError("Gemini API returned invalid JSON") from exc

        if not isinstance(body, dict):
            raise LLMProviderError("Gemini API returned unexpected response shape")

        candidates = body.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise LLMProviderError("Gemini API returned no candidates")

        first = candidates[0]
        if not isinstance(first, dict):
            raise LLMProviderError("Gemini API candidate has invalid shape")
        content = first.get("content")
        if not isinstance(content, dict):
            raise LLMProviderError("Gemini API candidate missing content")
        parts = content.get("parts")
        if not isinstance(parts, list) or not parts:
            raise LLMProviderError("Gemini API candidate missing text parts")

        chunks: list[str] = []
        for part in parts:
            if isinstance(part, dict):
                txt = part.get("text")
                if isinstance(txt, str) and txt:
                    chunks.append(txt)

        text = "".join(chunks).strip()
        if not text:
            raise LLMProviderError("Gemini API returned empty text")

        return LLMResult(
            text=text,
            provider=self.provider_name,
            model=self._model,
        )


def llm_provider_from_settings(settings: Settings) -> LLMProvider:
    """Resolve the active `LLMProvider` from `Settings`.

    Uses `GeminiLLMProvider` only when `llm_provider == "gemini"` and
    `llm_api_key` is non-empty; otherwise returns `DeterministicFallbackProvider`.
    """
    if settings.llm_provider.strip().lower() == "gemini" and settings.llm_api_key.strip():
        return GeminiLLMProvider(
            api_key=settings.llm_api_key.strip(),
            model=settings.llm_model.strip() or "gemini-2.5-flash",
            base_url=settings.llm_base_url.strip() or "https://generativelanguage.googleapis.com",
        )
    return DeterministicFallbackProvider()


# =============================================================================
# NUMERIC GROUNDING VERIFIER
# =============================================================================

_CURRENCY_TOKEN_RE = re.compile(
    r"(?<!\w)([+-]?)\$([+-]?)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?([kKmM])?(?!\w)"
)
_PERCENT_TOKEN_RE = re.compile(
    r"(?<!\w)[+-]?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?%"
)
_MULTIPLIER_TOKEN_RE = re.compile(
    r"(?<!\w)(\d+(?:\.\d+)?)x(?!\w)"
)
_STANDALONE_NUMERIC_RE = re.compile(
    r"^[+-]?\$?[+-]?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?([kKmM%x])?$"
)

_THOUSAND = Decimal("1000")
_MILLION = Decimal("1000000")
_HUNDRED = Decimal("100")
_EPS = Decimal("0.0001")


def _try_decimal(raw: str) -> Decimal | None:
    try:
        val = Decimal(raw)
    except InvalidOperation:
        return None
    if not val.is_finite():
        return None
    return val


def _extract_numeric_tokens_from_text(text: str, out: set[Decimal]) -> None:
    """Extract currency, percentage, and multiplier numbers embedded in fact strings."""
    for m in _CURRENCY_TOKEN_RE.finditer(text):
        digits = m.group(3).replace(",", "")
        frac = m.group(4)
        suffix = (m.group(5) or "").lower()
        val = _try_decimal(f"{digits}.{frac}" if frac is not None else digits)
        if val is None:
            continue
        if suffix == "k":
            val *= _THOUSAND
        elif suffix == "m":
            val *= _MILLION
        out.add(abs(val))

    for m in _PERCENT_TOKEN_RE.finditer(text):
        digits = m.group(1).replace(",", "")
        frac = m.group(2)
        val = _try_decimal(f"{digits}.{frac}" if frac is not None else digits)
        if val is not None:
            out.add(abs(val))

    for m in _MULTIPLIER_TOKEN_RE.finditer(text):
        val = _try_decimal(m.group(1))
        if val is not None:
            out.add(abs(val))


def _collect_fact_numbers(obj: Any, out: set[Decimal]) -> None:
    """Recursively collect non-negative Decimal magnitudes from computed facts."""
    if obj is None or isinstance(obj, bool):
        return
    if isinstance(obj, Decimal):
        if obj.is_finite():
            out.add(abs(obj))
        return
    if isinstance(obj, int):
        out.add(abs(Decimal(obj)))
        return
    if isinstance(obj, float):
        val = _try_decimal(str(obj))
        if val is not None:
            out.add(abs(val))
        return
    if isinstance(obj, str):
        stripped = obj.strip()
        if not stripped:
            return
        m = _STANDALONE_NUMERIC_RE.fullmatch(stripped)
        if m is not None:
            digits = m.group(1).replace(",", "")
            frac = m.group(2)
            suffix = (m.group(3) or "").lower()
            val = _try_decimal(f"{digits}.{frac}" if frac is not None else digits)
            if val is not None:
                if suffix == "k":
                    val *= _THOUSAND
                elif suffix == "m":
                    val *= _MILLION
                out.add(abs(val))
            return
        _extract_numeric_tokens_from_text(stripped, out)
        return
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        for f in dataclasses.fields(obj):
            _collect_fact_numbers(getattr(obj, f.name), out)
        return
    if isinstance(obj, Mapping):
        for v in obj.values():
            _collect_fact_numbers(v, out)
        return
    if isinstance(obj, (list, tuple, set, frozenset)):
        for item in obj:
            _collect_fact_numbers(item, out)
        return


def _token_tolerance(frac_digits: int, scale: Decimal) -> Decimal:
    """Half-ULP rounding tolerance for a displayed number with `frac_digits` decimals
    and unit `scale` (1, 1_000 for `k`, 1_000_000 for `M`)."""
    unit = Decimal("1").scaleb(-frac_digits) * scale
    return (unit * Decimal("0.5")) + _EPS


def _matches_any(
    target: Decimal,
    candidates: set[Decimal],
    *,
    tolerance: Decimal,
    min_candidate: Decimal = Decimal("0"),
) -> bool:
    for c in candidates:
        if c < min_candidate:
            continue
        if abs(c - target) <= tolerance:
            return True
    return False


def verify_grounding(prose: str, facts: Any) -> tuple[bool, list[str]]:
    """Verify that every currency, percentage, and DSCR multiplier token in `prose`
    matches a computed number present in `facts` (exact, rounded, `k`/`M`-abbreviated,
    or `*100` percentage form).

    Returns `(is_grounded, warnings)`. Years (e.g. `2026`) and ISO dates are ignored.
    """
    raw_numbers: set[Decimal] = set()
    _collect_fact_numbers(facts, raw_numbers)

    # Also build percentage-scaled candidates (ratio * 100) for values stored as
    # fractions (e.g., occupancy 0.8642 -> 86.42%, gop_margin 0.412 -> 41.2%).
    pct_candidates: set[Decimal] = set(raw_numbers)
    for num in raw_numbers:
        if num <= Decimal("10"):
            pct_candidates.add(num * _HUNDRED)

    warnings: list[str] = []
    seen_warnings: set[str] = set()

    def _warn(token: str, kind: str) -> None:
        key = f"{kind}:{token}"
        if key not in seen_warnings:
            seen_warnings.add(key)
            warnings.append(f"Unverified {kind} figure in response: {token}")

    # 1. Currency tokens ($1,234.56, $12.3k, $1.2M)
    for m in _CURRENCY_TOKEN_RE.finditer(prose):
        token = m.group(0)
        digits = m.group(3).replace(",", "")
        frac = m.group(4)
        suffix = (m.group(5) or "").lower()
        base = _try_decimal(f"{digits}.{frac}" if frac is not None else digits)
        if base is None:
            continue
        frac_len = len(frac) if frac is not None else 0
        if suffix == "k":
            scale = _THOUSAND
            min_cand = Decimal("500")
        elif suffix == "m":
            scale = _MILLION
            min_cand = Decimal("500000")
        else:
            scale = Decimal("1")
            min_cand = Decimal("0")
        target = abs(base) * scale
        tol = _token_tolerance(frac_len, scale)
        if not _matches_any(target, raw_numbers, tolerance=tol, min_candidate=min_cand):
            _warn(token, "currency")

    # 2. Percentage tokens (86.4%, 12%)
    for m in _PERCENT_TOKEN_RE.finditer(prose):
        token = m.group(0)
        digits = m.group(1).replace(",", "")
        frac = m.group(2)
        base = _try_decimal(f"{digits}.{frac}" if frac is not None else digits)
        if base is None:
            continue
        frac_len = len(frac) if frac is not None else 0
        tol = _token_tolerance(frac_len, Decimal("1"))
        if not _matches_any(abs(base), pct_candidates, tolerance=tol):
            _warn(token, "percentage")

    # 3. Multiplier tokens (DSCR e.g. 1.58x)
    for m in _MULTIPLIER_TOKEN_RE.finditer(prose):
        token = m.group(0)
        raw_val = m.group(1)
        base = _try_decimal(raw_val)
        if base is None:
            continue
        frac_len = len(raw_val.split(".")[1]) if "." in raw_val else 0
        tol = _token_tolerance(frac_len, Decimal("1"))
        if not _matches_any(abs(base), raw_numbers, tolerance=tol):
            _warn(token, "multiplier")

    return (len(warnings) == 0, warnings)
