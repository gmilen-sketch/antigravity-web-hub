#!/usr/bin/env python3
"""Public Gemini Decision API Client (`public_decision_client.py` v1.7.0).

Role:
  Clean-Room Stdlib REST Client for `gemini-decision-1` (`src/autonomy_engine/public_decision_client.py`).

Purpose:
  Provides a zero-dependency, strictly opt-in Python `urllib.request` client for the
  public Gemini Decision endpoint (`POST https://generativelanguage.googleapis.com/v1beta/decisions`,
  model `gemini-decision-1`, header `x-goog-api-key: $GEMINI_API_KEY`) with optional public
  `gemini-3.5-flash-lite` `generateContent` JSON-schema fallback on HTTP `429`/`5xx`.
  Supports `noul`, `choice`, and `score` questions packed up to 1,000 questions per
  request, deterministic SHA-256 disk caching under `resolve_cache_dir()`, an offline /
  scheme route guard, and a 30-second fail-open circuit breaker. Disabled by default
  (`AGY_DECISION_MODE=off` or unset `GEMINI_API_KEY`) so default installs and unit tests
  make zero outbound network calls.

How It Is Used:
  - Imported by `src/autonomy_engine/posttool_output_reducer.py`,
    `src/hooks/kg_pre_invocation_hook.py`, `src/hooks/rules/rule_11_anonymization.py`,
    `src/hooks/stop_gate_lib/v421_calibration.py`, and `src/hooks/context_handoff_and_jit.py`.
  - Hermetic local self-test (mock `http.server`):
      `PYTHONDONTWRITEBYTECODE=1 python3 -B src/autonomy_engine/public_decision_client.py --self-test`
  - Live API probe (requires `GEMINI_API_KEY` and `AGY_DECISION_MODE=live`):
      `PYTHONDONTWRITEBYTECODE=1 python3 -B src/autonomy_engine/public_decision_client.py --live`
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import http.server
import json
import os
import pathlib
import re
import socket
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union
import urllib.error
import urllib.parse
import urllib.request

sys.dont_write_bytecode = True

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    from utils.runtime_paths import resolve_cache_dir as _resolve_cache_dir
except ImportError:
    _resolve_cache_dir = None

DEFAULT_DECISION_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
DEFAULT_DECISION_MODEL = "gemini-decision-1"
DEFAULT_FALLBACK_MODEL = ""
DEFAULT_TIMEOUT_S = 3.5
DEFAULT_CACHE_TTL_S = 3600.0
CIRCUIT_BREAKER_COOLDOWN_S = 30.0
MAX_PACKED_QUESTIONS = 1000
VALID_MODES = frozenset({"off", "hybrid", "live"})
VALID_QUESTION_TYPES = frozenset({"noul", "choice", "score"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SECRET_KEY_RE = re.compile(r"AIza[0-9A-Za-z_\-]{12,}")
_URL_KEY_PARAM_RE = re.compile(
    r"([?&](?:key|api_key|x-goog-api-key)=)(?:\[REDACTED_API_KEY\]|[^&\s'\"<>]+)",
    re.IGNORECASE,
)
_HEADER_KEY_RE = re.compile(
    r"""(\\*["']?(?:x-goog-api-key|api[_-]?key)\\*["']?\s*[:=]\s*\\*["']?)(?:\[REDACTED_API_KEY\]|[^\s'",;}\\\]]+)(\\*["']?)""",
    re.IGNORECASE,
)

_CLIENT_CACHE: Dict[Tuple[str, ...], "PublicDecisionClient"] = {}
_CLIENT_LOCK = threading.Lock()


def _serialize_criteria(
    qtype: str,
    criteria: Optional[Union[Mapping[str, Any], Sequence[Any]]],
) -> Optional[Union[Dict[str, str], List[str]]]:
    """Serializes question criteria to match `/v1beta/decisions` wire format."""
    if criteria is None:
        return None
    if isinstance(criteria, (str, bytes, bytearray)):
        if not criteria:
            return None
        raise ValueError(f"{qtype!r} question criteria must not be a bare string or bytes")
    if qtype == "score":
        levels: List[str] = []
        if isinstance(criteria, Mapping):
            if not criteria:
                return None
            for k, v in criteria.items():
                ks = str(k).strip()
                vs = str(v).strip()
                entry = f"{ks}: {vs}" if (ks and vs) else (ks or vs)
                if entry:
                    levels.append(entry)
        elif isinstance(criteria, Sequence):
            if not criteria:
                return None
            for item in criteria:
                s = str(item).strip()
                if s:
                    levels.append(s)
        else:
            raise ValueError("Score question criteria must be a mapping or sequence of strings")
        if not levels:
            raise ValueError("Score question criteria level descriptions must not be empty")
        return levels
    if isinstance(criteria, Mapping):
        if not criteria:
            return None
        return {str(k): str(v) for k, v in criteria.items()}
    raise ValueError(f"{qtype!r} question criteria must be a mapping of option names to strings")


@dataclass(frozen=True)
class DecisionQuestion:
    """Typed single question item packed inside a `/v1beta/decisions` request."""

    qid: str
    qtype: str
    instructions: str
    criteria: Optional[Union[Mapping[str, str], Sequence[str]]] = None

    def to_wire_dict(self) -> Dict[str, Any]:
        qtype = str(self.qtype or "noul").strip().lower()
        if qtype not in VALID_QUESTION_TYPES:
            raise ValueError(f"Unsupported decision question type: {qtype!r}")
        wire: Dict[str, Any] = {
            "type": qtype,
            "instructions": str(self.instructions or "").strip(),
        }
        wire_criteria = _serialize_criteria(qtype, self.criteria)
        if wire_criteria is not None:
            wire["criteria"] = wire_criteria
        return wire


@dataclass(frozen=True)
class DecisionAnswer:
    """Normalized answer parsed from a `/v1beta/decisions` or fallback JSON response."""

    qid: str
    qtype: str
    probability: Optional[float] = None
    selected: Optional[str] = None
    score: Optional[float] = None
    confidence: float = 0.0
    option_probabilities: Dict[str, float] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class DecisionResult:
    """Structured result envelope returned by `PublicDecisionClient.decide()`."""

    ok: bool
    answers: Dict[str, DecisionAnswer] = field(default_factory=dict)
    model: str = DEFAULT_DECISION_MODEL
    source: str = "disabled"
    latency_ms: float = 0.0
    usage_metadata: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    cache_hit: bool = False

    def get(self, qid: str) -> Optional[DecisionAnswer]:
        return self.answers.get(qid)


def _get_env(env: Optional[Mapping[str, str]] = None) -> Mapping[str, str]:
    return env if env is not None else os.environ


def get_decision_mode(env: Optional[Mapping[str, str]] = None) -> str:
    """Returns normalized `AGY_DECISION_MODE` (`off`, `hybrid`, or `live`; default `off`)."""
    raw = str(_get_env(env).get("AGY_DECISION_MODE") or "off").strip().lower()
    return raw if raw in VALID_MODES else "off"


def is_decision_mode_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Returns True strictly when `AGY_DECISION_MODE` is `hybrid`/`live` AND `GEMINI_API_KEY` is set."""
    env_map = _get_env(env)
    mode = get_decision_mode(env_map)
    if mode == "off":
        return False
    api_key = str(env_map.get("GEMINI_API_KEY") or "").strip()
    return bool(api_key)


def _safe_float(val: Any) -> Optional[float]:
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        try:
            return float(val.strip())
        except ValueError:
            return None
    return None


def _is_loopback_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        return host in _LOOPBACK_HOSTS
    except ValueError:
        return False


def validate_route_url(url: str, env: Optional[Mapping[str, str]] = None) -> Tuple[bool, str]:
    """Enforces HTTPS/loopback scheme hygiene and offline sandbox route guard."""
    env_map = _get_env(env)
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError as exc:
        return False, f"invalid_url: {exc}"
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in ("https", "http") or not host:
        return False, f"blocked_scheme_or_host: {url!r}"
    is_loopback = host in _LOOPBACK_HOSTS
    if scheme == "http" and not is_loopback:
        return False, f"plaintext_http_blocked_for_non_loopback_host: {host}"
    _truthy = ("1", "true", "yes")
    agy_offline = str(env_map.get("AGY_DECISION_OFFLINE") or "").strip().lower() in _truthy
    no_network = str(env_map.get("NO_NETWORK") or "").strip().lower() in _truthy
    if (agy_offline or no_network) and not is_loopback:
        return False, "offline_route_guard_active"
    return True, ""


def _parse_single_answer(qid: str, expected_type: str, payload: Any) -> DecisionAnswer:
    if not isinstance(payload, dict):
        prob = _safe_float(payload)
        if expected_type == "choice" and isinstance(payload, str):
            return DecisionAnswer(qid=qid, qtype="choice", selected=payload, confidence=0.85, raw={"value": payload})
        if expected_type == "score" and prob is not None:
            return DecisionAnswer(qid=qid, qtype="score", score=prob, confidence=0.85, raw={"value": payload})
        if prob is not None:
            conf = max(prob, 1.0 - prob) if 0.0 <= prob <= 1.0 else 0.85
            return DecisionAnswer(qid=qid, qtype=expected_type, probability=prob, confidence=conf, raw={"value": payload})
        return DecisionAnswer(qid=qid, qtype=expected_type, confidence=0.0, raw={"value": payload})

    qtype = str(payload.get("type") or expected_type or "noul").strip().lower()
    raw_conf = _safe_float(payload.get("confidence"))

    opt_probs: Dict[str, float] = {}
    for map_key in ("probabilities", "option_probabilities", "optionProbabilities", "scores", "distribution"):
        raw_map = payload.get(map_key)
        if isinstance(raw_map, dict):
            for k, v in raw_map.items():
                fv = _safe_float(v)
                if fv is not None:
                    opt_probs[str(k)] = fv
            if opt_probs:
                break

    prob: Optional[float] = None
    for pkey in ("noul", "probability", "true_probability", "trueProbability", "yes_probability", "yesProbability"):
        if pkey in payload:
            raw_pv = payload.get(pkey)
            if pkey == "noul" and isinstance(raw_pv, dict):
                raw_pv = raw_pv.get("noul")
            prob = _safe_float(raw_pv)
            if prob is not None:
                break

    selected: Optional[str] = None
    for skey in ("top_option", "topOption", "selected", "choice", "option", "answer", "label"):
        sval = payload.get(skey)
        if isinstance(sval, str) and sval.strip():
            selected = sval.strip()
            break
    if selected is None and qtype == "choice" and opt_probs:
        selected = max(opt_probs.items(), key=lambda kv: kv[1])[0]

    score: Optional[float] = None
    for sckey in ("expected_score", "expectedScore", "score", "value"):
        if sckey in payload:
            score = _safe_float(payload.get(sckey))
            if score is not None:
                break

    if qtype == "noul" and prob is None and score is not None and 0.0 <= score <= 1.0:
        prob = score
    if qtype == "noul" and prob is None and isinstance(payload.get("value"), bool):
        prob = 1.0 if payload["value"] else 0.0

    if raw_conf is not None:
        confidence = max(0.0, min(1.0, raw_conf))
    elif qtype == "noul" and prob is not None and 0.0 <= prob <= 1.0:
        confidence = max(prob, 1.0 - prob)
    elif qtype == "choice" and opt_probs:
        confidence = max(0.0, min(1.0, max(opt_probs.values())))
    elif selected is not None or score is not None or prob is not None:
        confidence = 0.85
    else:
        confidence = 0.0

    return DecisionAnswer(
        qid=qid,
        qtype=qtype,
        probability=prob,
        selected=selected,
        score=score,
        confidence=round(confidence, 6),
        option_probabilities=opt_probs,
        raw=dict(payload),
    )


def parse_decision_response(
    raw_body: Dict[str, Any],
    expected_types: Mapping[str, str],
) -> Tuple[Dict[str, DecisionAnswer], Dict[str, Any]]:
    """Resiliently parses `answers`/`results` and `usageMetadata` from decision JSON responses."""
    container: Dict[str, Any] = {}
    for key in ("answers", "results", "decisions"):
        cand = raw_body.get(key)
        if isinstance(cand, dict):
            container = cand
            break
        if isinstance(cand, list):
            for item in cand:
                if isinstance(item, dict):
                    item_id = str(item.get("id") or item.get("qid") or item.get("question_id") or "")
                    if item_id:
                        container[item_id] = item
            if container:
                break

    parsed: Dict[str, DecisionAnswer] = {}
    for qid, qtype in expected_types.items():
        if qid in container:
            parsed[qid] = _parse_single_answer(qid, qtype, container[qid])
    for qid, raw_ans in container.items():
        if qid not in parsed:
            parsed[qid] = _parse_single_answer(qid, "noul", raw_ans)

    usage: Dict[str, Any] = {}
    for ukey in ("usageMetadata", "usage_metadata", "usage"):
        ucand = raw_body.get(ukey)
        if isinstance(ucand, dict) and ucand:
            usage = ucand
            break
    return parsed, usage


class PublicDecisionClient:
    """Stdlib fail-open REST client for `POST /v1beta/decisions` (`gemini-decision-1`)."""

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        mode: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: Optional[float] = None,
        fallback_model: Optional[str] = None,
        fallback_base_url: Optional[str] = None,
        cache_dir: Optional[Union[str, pathlib.Path]] = None,
        cache_ttl_s: float = DEFAULT_CACHE_TTL_S,
        breaker_cooldown_s: float = CIRCUIT_BREAKER_COOLDOWN_S,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._env: Dict[str, str] = dict(env) if env is not None else dict(os.environ)
        self.mode = (mode or get_decision_mode(self._env)).strip().lower()
        if self.mode not in VALID_MODES:
            self.mode = "off"
        self.api_key = str(api_key if api_key is not None else (self._env.get("GEMINI_API_KEY") or "")).strip()
        self.model = str(model or self._env.get("AGY_DECISION_MODEL") or DEFAULT_DECISION_MODEL).strip()
        self.base_url = str(base_url or self._env.get("AGY_DECISION_BASE_URL") or DEFAULT_DECISION_BASE_URL).strip()
        raw_to = timeout_s if timeout_s is not None else self._env.get("AGY_DECISION_TIMEOUT_S", DEFAULT_TIMEOUT_S)
        try:
            self.timeout_s = max(0.1, float(raw_to))
        except (TypeError, ValueError):
            self.timeout_s = DEFAULT_TIMEOUT_S
        self.fallback_model = str(
            fallback_model
            if fallback_model is not None
            else (self._env.get("AGY_DECISION_FALLBACK_MODEL") or DEFAULT_FALLBACK_MODEL)
        ).strip()
        self.fallback_base_url = str(
            fallback_base_url
            if fallback_base_url is not None
            else (self._env.get("AGY_DECISION_FALLBACK_BASE_URL") or "")
        ).strip()
        self.cache_ttl_s = max(0.0, float(cache_ttl_s))
        self.breaker_cooldown_s = max(0.0, float(breaker_cooldown_s))

        if cache_dir is not None:
            base_cache = pathlib.Path(os.path.expanduser(str(cache_dir)))
        elif _resolve_cache_dir is not None:
            try:
                base_cache = _resolve_cache_dir(ensure_dir=False, env=self._env)
            except OSError:
                base_cache = pathlib.Path(tempfile.gettempdir())
        else:
            base_cache = pathlib.Path(tempfile.gettempdir())
        self.cache_dir = base_cache / "public_decision_cache"
        self._breaker_lock = threading.Lock()
        self._breaker_open_until: float = 0.0
        self._breaker_key = hashlib.sha256(self.base_url.encode("utf-8", errors="replace")).hexdigest()[:12]
        self._breaker_file = self.cache_dir / f"breaker_{self._breaker_key}.json"

    def _scrub_secret(self, text: str) -> str:
        """Redacts configured API keys, `AIza...` tokens, and key query/header values from errors/logs."""
        cleaned = str(text or "")
        if self.api_key:
            cleaned = cleaned.replace(self.api_key, "[REDACTED_API_KEY]")
            for enc in (
                urllib.parse.quote(self.api_key, safe=""),
                urllib.parse.quote_plus(self.api_key),
            ):
                if enc and enc != self.api_key:
                    cleaned = re.sub(re.escape(enc), "[REDACTED_API_KEY]", cleaned, flags=re.IGNORECASE)
        cleaned = _SECRET_KEY_RE.sub("[REDACTED_API_KEY]", cleaned)
        cleaned = _URL_KEY_PARAM_RE.sub(r"\1[REDACTED_API_KEY]", cleaned)
        cleaned = _HEADER_KEY_RE.sub(r"\1[REDACTED_API_KEY]\2", cleaned)
        return cleaned

    def is_enabled(self) -> bool:
        return self.mode in ("hybrid", "live") and bool(self.api_key)

    def _is_breaker_open(self, now: Optional[float] = None) -> bool:
        t = time.time() if now is None else now
        with self._breaker_lock:
            if t < self._breaker_open_until:
                return True
        try:
            if not self._breaker_file.is_file():
                return False
            data = json.loads(self._breaker_file.read_text(encoding="utf-8"))
            open_until = float(data.get("open_until", 0.0))
            if t < open_until:
                with self._breaker_lock:
                    self._breaker_open_until = max(self._breaker_open_until, open_until)
                return True
        except (OSError, ValueError, TypeError):
            return False
        return False

    def _trip_breaker(self, reason: str) -> None:
        if self.breaker_cooldown_s <= 0:
            return
        safe_reason = self._scrub_secret(reason)[:200]
        open_until = time.time() + self.breaker_cooldown_s
        with self._breaker_lock:
            self._breaker_open_until = open_until
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_dir / f".breaker_{self._breaker_key}.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_text(json.dumps({"open_until": open_until, "reason": safe_reason}), encoding="utf-8")
            os.replace(tmp, self._breaker_file)
        except OSError:
            return

    def reset_breaker(self) -> None:
        with self._breaker_lock:
            self._breaker_open_until = 0.0
        try:
            if self._breaker_file.exists():
                self._breaker_file.unlink()
        except OSError:
            return

    def _cache_key(self, input_text: str, wire_questions: Dict[str, Dict[str, Any]]) -> str:
        canonical = json.dumps(
            {"model": self.model, "input": input_text, "questions": wire_questions},
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8", errors="replace")).hexdigest()[:32]

    def _read_cache(self, key: str, expected_types: Mapping[str, str]) -> Optional[DecisionResult]:
        if self.cache_ttl_s <= 0:
            return None
        cpath = self.cache_dir / f"{key}.json"
        try:
            if not cpath.is_file():
                return None
            blob = json.loads(cpath.read_text(encoding="utf-8"))
            ts = float(blob.get("ts", 0.0))
            if time.time() - ts > self.cache_ttl_s:
                return None
            raw_body = blob.get("response")
            if not isinstance(raw_body, dict):
                return None
            answers, usage = parse_decision_response(raw_body, expected_types)
            return DecisionResult(
                ok=True,
                answers=answers,
                model=str(blob.get("model") or self.model),
                source="cache",
                latency_ms=0.0,
                usage_metadata=usage,
                cache_hit=True,
            )
        except (OSError, ValueError, TypeError):
            return None

    def _write_cache(self, key: str, model: str, raw_body: Dict[str, Any]) -> None:
        if self.cache_ttl_s <= 0:
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            cpath = self.cache_dir / f"{key}.json"
            tmp = self.cache_dir / f".{key}.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_text(
                json.dumps({"ts": time.time(), "model": model, "response": raw_body}, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp, cpath)
        except OSError:
            return

    def _post_json(self, url: str, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any], str]:
        encoded = json.dumps(body).encode("utf-8", errors="replace")
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={
                "x-goog-api-key": self.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            opener = (
                urllib.request.build_opener(urllib.request.ProxyHandler({}))
                if _is_loopback_url(url)
                else urllib.request.build_opener()
            )
            with opener.open(req, timeout=self.timeout_s) as resp:
                status = int(getattr(resp, "status", 200))
                raw_txt = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw_txt) if raw_txt.strip() else {}
                if not isinstance(parsed, dict):
                    return status, {}, "non_object_json_response"
                return status, parsed, ""
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read(16384).decode("utf-8", errors="replace")
            except OSError:
                err_body = str(exc)
            scrubbed = self._scrub_secret(f"HTTP {exc.code}: {err_body}")
            return int(exc.code), {}, scrubbed[:260]
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ValueError) as exc:
            return 0, {}, self._scrub_secret(f"{type(exc).__name__}: {exc}")[:260]

    def _resolve_fallback_url(self) -> str:
        if self.fallback_base_url:
            return self.fallback_base_url
        parsed = urllib.parse.urlparse(self.base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        return f"{origin}/v1beta/models/{self.fallback_model}:generateContent"

    def _call_generate_content_fallback(
        self,
        input_text: str,
        wire_questions: Dict[str, Dict[str, Any]],
        expected_types: Mapping[str, str],
    ) -> Tuple[bool, Dict[str, Any], str]:
        if not self.fallback_model:
            return False, {}, "no_fallback_model"
        fb_url = self._resolve_fallback_url()
        route_ok, route_err = validate_route_url(fb_url, self._env)
        if not route_ok:
            return False, {}, route_err

        prompt_payload = {
            "task": "Evaluate every question against the input and return strictly JSON matching {\"answers\": {<qid>: {...}}}.",
            "rules": {
                "noul": "Return {\"type\": \"noul\", \"probability\": <0.0..1.0>, \"confidence\": <0.0..1.0>}.",
                "choice": "Return {\"type\": \"choice\", \"top_option\": \"<key>\", \"confidence\": <0.0..1.0>}.",
                "score": "Return {\"type\": \"score\", \"expected_score\": <float>, \"confidence\": <0.0..1.0>}.",
            },
            "input": input_text,
            "questions": wire_questions,
        }
        req_body = {
            "contents": [{"role": "user", "parts": [{"text": json.dumps(prompt_payload)}]}],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
            },
        }
        status, parsed, err = self._post_json(fb_url, req_body)
        if status < 200 or status >= 300 or err:
            return False, {}, err or f"fallback_http_{status}"

        # Extract JSON either directly (answers/results) or from candidates[0].content.parts[0].text
        if "answers" in parsed or "results" in parsed:
            return True, parsed, ""
        cands = parsed.get("candidates")
        if isinstance(cands, list) and cands:
            parts = ((cands[0].get("content") or {}).get("parts") or []) if isinstance(cands[0], dict) else []
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    txt = part["text"].strip()
                    if txt.startswith("```"):
                        txt = txt.strip("`").lstrip("json").strip()
                    try:
                        inner = json.loads(txt)
                        if isinstance(inner, dict):
                            if "answers" not in inner and "results" not in inner:
                                inner = {"answers": inner}
                            if "usageMetadata" in parsed and "usageMetadata" not in inner:
                                inner["usageMetadata"] = parsed["usageMetadata"]
                            return True, inner, ""
                    except ValueError:
                        continue
        return False, {}, "fallback_unparseable_response"

    def _normalize_questions(
        self,
        questions: Union[Sequence[DecisionQuestion], Mapping[str, Mapping[str, Any]]],
    ) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
        wire: Dict[str, Dict[str, Any]] = {}
        expected_types: Dict[str, str] = {}
        if isinstance(questions, Mapping):
            for qid, qdef in questions.items():
                key = str(qid)
                if isinstance(qdef, DecisionQuestion):
                    w = qdef.to_wire_dict()
                elif isinstance(qdef, Mapping):
                    qtype = str(qdef.get("type") or qdef.get("qtype") or "noul").strip().lower()
                    if qtype not in VALID_QUESTION_TYPES:
                        raise ValueError(f"Unsupported decision question type: {qtype!r}")
                    w = {"type": qtype, "instructions": str(qdef.get("instructions") or "").strip()}
                    wire_criteria = _serialize_criteria(qtype, qdef.get("criteria"))
                    if wire_criteria is not None:
                        w["criteria"] = wire_criteria
                else:
                    raise ValueError(f"Invalid question definition for {key!r}")
                wire[key] = w
                expected_types[key] = w["type"]
        else:
            for item in questions:
                if not isinstance(item, DecisionQuestion):
                    raise ValueError("Sequence items must be DecisionQuestion instances")
                w = item.to_wire_dict()
                wire[item.qid] = w
                expected_types[item.qid] = w["type"]
        return wire, expected_types

    def decide(
        self,
        input_text: str,
        questions: Union[Sequence[DecisionQuestion], Mapping[str, Mapping[str, Any]]],
        *,
        use_cache: bool = True,
        allow_fallback: bool = True,
    ) -> DecisionResult:
        """Evaluates up to 1,000 packed questions against `input_text` with caching and fail-open fallback."""
        started = time.monotonic()
        if not self.is_enabled():
            return DecisionResult(
                ok=False,
                model=self.model,
                source="disabled",
                error="AGY_DECISION_MODE is off or GEMINI_API_KEY is unset",
            )

        try:
            wire_questions, expected_types = self._normalize_questions(questions)
        except ValueError as exc:
            return DecisionResult(ok=False, model=self.model, source="error", error=str(exc))
        if not wire_questions:
            return DecisionResult(ok=True, model=self.model, source="empty")

        # Pack into batches of <= MAX_PACKED_QUESTIONS (1,000) per HTTP request
        q_items = list(wire_questions.items())
        if len(q_items) > MAX_PACKED_QUESTIONS:
            merged_answers: Dict[str, DecisionAnswer] = {}
            merged_usage: Dict[str, Any] = {}
            all_cache = True
            for start in range(0, len(q_items), MAX_PACKED_QUESTIONS):
                batch_q = dict(q_items[start : start + MAX_PACKED_QUESTIONS])
                sub = self.decide(input_text, batch_q, use_cache=use_cache, allow_fallback=allow_fallback)
                if not sub.ok:
                    return sub
                merged_answers.update(sub.answers)
                all_cache = all_cache and sub.cache_hit
                for uk, uv in sub.usage_metadata.items():
                    if isinstance(uv, int) and not isinstance(uv, bool):
                        merged_usage[uk] = int(merged_usage.get(uk, 0)) + uv
            return DecisionResult(
                ok=True,
                answers=merged_answers,
                model=self.model,
                source="cache" if all_cache else "live",
                latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                usage_metadata=merged_usage,
                cache_hit=all_cache,
            )

        cache_key = self._cache_key(input_text, wire_questions)
        if use_cache:
            cached = self._read_cache(cache_key, expected_types)
            if cached is not None:
                return cached

        route_ok, route_err = validate_route_url(self.base_url, self._env)
        if not route_ok:
            return DecisionResult(
                ok=False,
                model=self.model,
                source="offline",
                latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                error=self._scrub_secret(route_err),
            )

        if self._is_breaker_open():
            return DecisionResult(
                ok=False,
                model=self.model,
                source="circuit_open",
                latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                error="circuit_breaker_open",
            )

        req_body = {
            "model": self.model,
            "input": str(input_text or ""),
            "questions": wire_questions,
        }
        status, parsed_body, err = self._post_json(self.base_url, req_body)
        if 200 <= status < 300 and not err:
            answers, usage = parse_decision_response(parsed_body, expected_types)
            if answers:
                self.reset_breaker()
                if use_cache:
                    self._write_cache(cache_key, self.model, parsed_body)
                return DecisionResult(
                    ok=True,
                    answers=answers,
                    model=self.model,
                    source="live",
                    latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                    usage_metadata=usage,
                    cache_hit=False,
                )
            err = "empty_answers_in_decision_response"

        # Optional public gemini-3.5-flash-lite REST fallback on 429 / 5xx
        if allow_fallback and self.fallback_model and (status == 429 or 500 <= status < 600):
            fb_ok, fb_body, fb_err = self._call_generate_content_fallback(
                str(input_text or ""), wire_questions, expected_types
            )
            if fb_ok:
                answers, usage = parse_decision_response(fb_body, expected_types)
                if answers:
                    self.reset_breaker()
                    if use_cache:
                        self._write_cache(cache_key, self.fallback_model, fb_body)
                    return DecisionResult(
                        ok=True,
                        answers=answers,
                        model=self.fallback_model,
                        source="fallback",
                        latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                        usage_metadata=usage,
                        cache_hit=False,
                    )
                err = f"{err}; fallback_empty"
            else:
                err = f"{err}; fallback_failed: {fb_err}"

        safe_err = self._scrub_secret(err or f"http_{status}")
        self._trip_breaker(safe_err)
        return DecisionResult(
            ok=False,
            model=self.model,
            source="error",
            latency_ms=round((time.monotonic() - started) * 1000.0, 2),
            error=safe_err,
        )


def get_shared_decision_client(
    env: Optional[Mapping[str, str]] = None,
    cache_dir: Optional[Union[str, pathlib.Path]] = None,
) -> PublicDecisionClient:
    """Returns a cached `PublicDecisionClient` keyed by active environment configuration."""
    env_map = _get_env(env)
    api_key = str(env_map.get("GEMINI_API_KEY") or "").strip()
    key_hash = hashlib.sha256(api_key.encode("utf-8", errors="replace")).hexdigest()[:12] if api_key else ""
    sig = (
        get_decision_mode(env_map),
        str(env_map.get("AGY_DECISION_MODEL") or DEFAULT_DECISION_MODEL),
        str(env_map.get("AGY_DECISION_BASE_URL") or DEFAULT_DECISION_BASE_URL),
        str(env_map.get("AGY_DECISION_TIMEOUT_S") or DEFAULT_TIMEOUT_S),
        str(env_map.get("AGY_DECISION_FALLBACK_MODEL") or DEFAULT_FALLBACK_MODEL),
        str(env_map.get("AGY_DECISION_FALLBACK_BASE_URL") or ""),
        str(env_map.get("AGY_DECISION_OFFLINE") or ""),
        str(env_map.get("NO_NETWORK") or ""),
        str(env_map.get("AGY_CACHE_DIR") or ""),
        str(env_map.get("XDG_CACHE_HOME") or ""),
        str(env_map.get("HOME") or ""),
        str(cache_dir or ""),
        key_hash,
    )
    with _CLIENT_LOCK:
        client = _CLIENT_CACHE.get(sig)
        if client is None:
            client = PublicDecisionClient(env=env_map, cache_dir=cache_dir)
            if len(_CLIENT_CACHE) > 32:
                _CLIENT_CACHE.clear()
            _CLIENT_CACHE[sig] = client
        return client


def run_self_test() -> Dict[str, Any]:
    """Runs a hermetic local `http.server` self-test covering noul/choice/score, cache, fallback, and breaker."""
    calls: Dict[str, int] = {"decisions": 0, "fallback": 0}
    force_503 = {"enabled": False}

    class _MockHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            req_json = json.loads(raw)
            if self.path.endswith("/v1beta/decisions"):
                calls["decisions"] += 1
                if force_503["enabled"]:
                    body = json.dumps({"error": "service unavailable"}).encode("utf-8")
                    self.send_response(503)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                answers = {}
                for qid, qdef in (req_json.get("questions") or {}).items():
                    qt = qdef.get("type", "noul")
                    if qt == "noul":
                        answers[qid] = {"type": "noul", "noul": 0.94, "confidence": 0.98}
                    elif qt == "choice":
                        opts = list((qdef.get("criteria") or {"other": ""}).keys())
                        answers[qid] = {"type": "choice", "choice": opts[0], "confidence": 0.92}
                    else:
                        if "criteria" in qdef and not isinstance(qdef["criteria"], list):
                            err_body = json.dumps({"error": "score criteria must be a list of strings"}).encode("utf-8")
                            self.send_response(400)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(err_body)))
                            self.end_headers()
                            self.wfile.write(err_body)
                            return
                        answers[qid] = {"type": "score", "score": 0.85, "confidence": 0.91}
                body = json.dumps({
                    "answers": answers,
                    "usage": {"total_input_tokens": 42, "total_output_tokens": 0, "total_tokens": 42},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if ":generateContent" in self.path:
                calls["fallback"] += 1
                inner = {"answers": {"q_fb": {"type": "noul", "probability": 0.88, "confidence": 0.90}}}
                body = json.dumps({
                    "candidates": [{"content": {"parts": [{"text": json.dumps(inner)}]}}],
                    "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 12, "totalTokenCount": 42},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            base_url = f"http://127.0.0.1:{port}/v1beta/decisions"
            # 1. Default off mode makes zero HTTP calls
            off_client = PublicDecisionClient(api_key="", mode="off", base_url=base_url, cache_dir=tmp)
            off_res = off_client.decide("ctx", [DecisionQuestion("q1", "noul", "Yes?")])
            assert not off_res.ok and off_res.source == "disabled" and calls["decisions"] == 0

            # 2. Live packed noul/choice/score + cache hit
            client = PublicDecisionClient(
                api_key="test-key",
                mode="live",
                base_url=base_url,
                fallback_model="gemini-3.5-flash-lite",
                cache_dir=tmp,
            )
            qs = [
                DecisionQuestion("q_noul", "noul", "Relevant?"),
                DecisionQuestion("q_choice", "choice", "Pick skill", {"diagram-renderer": "diagrams", "other": "none"}),
                DecisionQuestion("q_score", "score", "Quality", {"low": "poor", "high": "excellent"}),
                DecisionQuestion("q_score_seq", "score", "Clarity", ["unclear", "clear"]),
            ]
            r1 = client.decide("Build an architecture diagram", qs)
            r2 = client.decide("Build an architecture diagram", qs)

            # 3. 503 triggers gemini-3.5-flash-lite fallback
            force_503["enabled"] = True
            r_fb = client.decide("Fallback test", [DecisionQuestion("q_fb", "noul", "Need fallback?")], use_cache=False)

            # 4. Without fallback, 503 opens 30s circuit breaker
            no_fb = PublicDecisionClient(api_key="test-key", mode="live", base_url=base_url, fallback_model="", cache_dir=tmp)
            r_err = no_fb.decide("Breaker trigger", [DecisionQuestion("q_b", "noul", "Fail?")], use_cache=False)
            r_open = no_fb.decide("Breaker open", [DecisionQuestion("q_b2", "noul", "Skip?")], use_cache=False)

            ok = (
                r1.ok
                and r1.answers["q_noul"].probability == 0.94
                and r1.answers["q_choice"].selected == "diagram-renderer"
                and r1.answers["q_score"].score == 0.85
                and r1.answers["q_score_seq"].score == 0.85
                and r1.usage_metadata.get("total_tokens") == 42
                and r2.ok
                and r2.cache_hit
                and calls["decisions"] == 3  # r1, r_fb primary 503, r_err primary 503 (r2 cached, r_open breaker)
                and r_fb.ok
                and r_fb.source == "fallback"
                and calls["fallback"] == 1
                and (not r_err.ok)
                and r_err.source == "error"
                and (not r_open.ok)
                and r_open.source == "circuit_open"
            )
            return {
                "verdict": "PASS" if ok else "FAIL",
                "calls": calls,
                "cache_hit_verified": r2.cache_hit,
                "fallback_verified": r_fb.source == "fallback",
                "breaker_verified": r_open.source == "circuit_open",
            }
    finally:
        server.shutdown()
        server.server_close()


def run_live_probe() -> Dict[str, Any]:
    """Runs a minimal live probe against `/v1beta/decisions` when `GEMINI_API_KEY` is configured."""
    env = dict(os.environ)
    if not str(env.get("GEMINI_API_KEY") or "").strip():
        return {"verdict": "SKIP", "reason": "GEMINI_API_KEY is unset"}
    env.setdefault("AGY_DECISION_MODE", "live")
    client = PublicDecisionClient(env=env, mode="live")
    res = client.decide(
        "User asked to draw a Google Cloud architecture diagram in Mermaid.",
        [
            DecisionQuestion("is_diagram", "noul", "Is the user asking for a diagram?"),
            DecisionQuestion(
                "skill_choice",
                "choice",
                "Which skill matches best?",
                {"diagram-renderer": "Architecture and Mermaid diagrams", "other": "None of the above"},
            ),
            DecisionQuestion(
                "diagram_urgency",
                "score",
                "Rate how clearly the request calls for a diagram.",
                ["No diagram requested", "Explicit diagram request"],
            ),
        ],
        use_cache=False,
    )
    return {
        "verdict": "PASS" if res.ok else "FAIL",
        "source": res.source,
        "model": res.model,
        "latency_ms": res.latency_ms,
        "usage": res.usage_metadata,
        "answers": {
            k: {"probability": v.probability, "selected": v.selected, "score": v.score, "confidence": v.confidence}
            for k, v in res.answers.items()
        },
        "error": res.error,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Public Gemini Decision API Client (v1.7.0)")
    parser.add_argument("--self-test", action="store_true", help="Run hermetic local HTTP mock self-test")
    parser.add_argument("--live", action="store_true", help="Run live probe against /v1beta/decisions")
    args = parser.parse_args()
    if args.self_test:
        out = run_self_test()
        print(json.dumps(out, indent=2))
        return 0 if out["verdict"] == "PASS" else 1
    if args.live:
        out = run_live_probe()
        print(json.dumps(out, indent=2))
        return 0 if out["verdict"] in ("PASS", "SKIP") else 1
    print(json.dumps({
        "enabled": is_decision_mode_enabled(),
        "mode": get_decision_mode(),
        "model": os.environ.get("AGY_DECISION_MODEL", DEFAULT_DECISION_MODEL),
        "base_url": os.environ.get("AGY_DECISION_BASE_URL", DEFAULT_DECISION_BASE_URL),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
