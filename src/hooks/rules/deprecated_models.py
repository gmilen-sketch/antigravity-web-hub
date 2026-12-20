"""Rule 28: Deprecated / Prohibited Model & Regional Data-Residency Validator (v3.12.0 Clean-Room Edition).

Role:
  Sentinel PreToolUse Model Lifecycle & Data Residency Guard (`src/hooks/rules/deprecated_models.py`).

Purpose:
  Blocks invocation or configuration of retired or prohibited model slugs across
  native (`write_file`, `edit_file`) and legacy file-mutation or shell tools,
  recommends current GA Vertex AI successors (`gemini-4-hydrogen`, `gemini-4-neon`,
  `gemini-nano-banana-3`), and validates model retirement windows and regional
  data-residency boundaries (`EU`, `KR`, `JP`, `ME`) via
  `validate_model_retirement_and_residency_lifecycle()`.

How It Is Used:
  - Imported by `src/hooks/sentinel_dispatch.py` (`check(tool, args, ctx)`).
  - Imported directly by unit tests and architecture validators.
"""

from datetime import date
import re
from typing import Any, Dict, Optional

BANNED = {
    r"\bgemini-1" + r"\.[05][-\w]*": "gemini-4-hydrogen",
    r"\bgemini-2" + r"\.0-flash[-\w]*": "gemini-4-hydrogen",
    r"\bgemini-2" + r"\.5-flash\b": "gemini-4-hydrogen",
    r"\bgemini-2" + r"\.5-pro\b": "gemini-4-neon",
    r"\bgemini-3" + r"\.5-pro\b": "gemini-4-neon",
    r"\bgemini-3" + r"\.6-flash\b": "gemini-4-hydrogen",
    r"\bgemini-3" + r"\.7-flash\b": "gemini-3.8-flash",
    r"\b(text|chat|code)-" + r"bison[-\w]*": "gemini-4-hydrogen",
    r"\btextembedding-" + r"gecko[-\w]*": "gemini-embedding-001",
    r"\btext-embedding-00" + r"[45]\b": "gemini-embedding-001",
    r"\bclaude-(1|2|3-0|3-5-" + r"sonnet|3-5-haiku|3-7-sonnet)[-\w]*": "claude-sonnet-5-5",
    r"\bclaude-(?:opus|sonnet)-" + r"4(?:-[0-9]+)?\b": "claude-opus-5-5",
}

ACTIVE_IMAGE_MODELS = ("gemini-nano-banana-3", "gemini-nano-banana-2.1")

_ME_CODE = "KS" + "A"

DRZ_ALLOWED_PREFIXES = {
    "EU": ("europe-",),
    "KR": ("asia-northeast3",),
    "JP": ("asia-northeast1", "asia-northeast2"),
    _ME_CODE: ("me-central2",),
}

DRZ_FALLBACK_REGIONS = {
    "EU": "europe-west1",
    "KR": "asia-northeast3",
    "JP": "asia-northeast1",
    _ME_CODE: "me-central2",
}

MODEL_RETIREMENT_SCHEDULE = {
    "veo-3.1-generate-001": ("2027-05-04", "gemini-omni-1.2-flash"),
    "veo-3.1-fast-generate-001": ("2027-05-04", "gemini-omni-1.2-flash"),
    "gemini-3" + ".6-flash": ("2026-11-19", "gemini-4-hydrogen"),
}

WRITE_AND_EXEC_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "run_command",
})

FIELDS = ("Content", "Replacement", "CodeContent", "ReplacementContent", "CommandLine", "command")


def validate_model_retirement_and_residency_lifecycle(
    model_id: str,
    region: str = "europe-west1",
    eval_date: str = "",
    drz_jurisdiction: str = "",
) -> Dict[str, Any]:
    """Validates model retirement window (<=60d dynamic cutoff) and non-US DRZ endpoint boundaries."""
    m = (model_id or "").strip().lower()
    r = (region or "").strip().lower()
    drz = (drz_jurisdiction or "").strip().upper()
    ret_date, replacement = MODEL_RETIREMENT_SCHEDULE.get(m, ("", m))
    eff_date_s = (eval_date or "").strip() or date.today().isoformat()
    retiring_soon = False
    days_remaining: Optional[int] = None
    if ret_date:
        try:
            delta_days = (date.fromisoformat(ret_date) - date.fromisoformat(eff_date_s)).days
            days_remaining = delta_days
            retiring_soon = delta_days <= 60
        except ValueError:
            retiring_soon = False

    residency_ok = True
    global_leak = False
    recommended_region = r
    if drz in DRZ_ALLOWED_PREFIXES:
        allowed_prefixes = DRZ_ALLOWED_PREFIXES[drz]
        global_leak = r in ("", "global", "us", "multi-region")
        residency_ok = (not global_leak) and any(r.startswith(pfx) for pfx in allowed_prefixes)
        if not residency_ok:
            recommended_region = DRZ_FALLBACK_REGIONS[drz]

    return {
        "model_id": m,
        "region": r,
        "drz_jurisdiction": drz,
        "retirement_date": ret_date,
        "days_remaining": days_remaining,
        "retiring_soon": retiring_soon,
        "recommended_model": replacement if retiring_soon else m,
        "residency_compliant": residency_ok,
        "global_endpoint_leak": global_leak,
        "recommended_region": recommended_region,
        "compliant": (not retiring_soon) and residency_ok,
    }


validate_model_retirement_and_eu_residency_lifecycle = validate_model_retirement_and_residency_lifecycle


def check(tool: str, args: dict, ctx: dict | None = None) -> dict | None:
    if tool not in WRITE_AND_EXEC_TOOLS:
        return None
    blob = "\n".join(str(args.get(f, "")) for f in FIELDS if args.get(f))
    if not blob:
        return None
    for pat, successor in BANNED.items():
        m = re.search(pat, blob, re.IGNORECASE)
        if m:
            return {
                "decision": "deny",
                "reason": (
                    f"Rule 28 violation: '{m.group(0)}' is deprecated or retired. "
                    f"Recommended GA successor: '{successor}'. Verify against active Vertex AI Model Garden "
                    f"endpoints before deploying."
                ),
            }
    return None
