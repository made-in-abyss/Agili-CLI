import requests

# Curated free NVIDIA NIM chat models with verified descriptions and tool-calling status.
NVIDIA_MODELS: dict[str, dict] = {
    "qwen/qwen4-35b-a3b": {
        "desc": "Default. Fast 35B MoE (3B active), 1M ctx, VLM, strong coding/tools + thinking.",
        "tools": True,
        "vision": True,
        "tier": "balanced",
    },
    "nvidia/nemotron-3.5-lightning-30b-a3b": {
        "desc": "Ultra-fast 30B MoE hybrid Mamba-Transformer; low-latency coding & tool use.",
        "tools": True,
        "vision": False,
        "tier": "fast",
    },
    "nvidia/nemotron-3.5-super-vl-120b-a12b": {
        "desc": "High-capacity 120B (12B active) multimodal VLM reasoning & coding, 1M ctx.",
        "tools": True,
        "vision": True,
        "tier": "smart",
    },
    "nvidia/nemotron-3-ultra-550b-a55b": {
        "desc": "Flagship 550B MoE (55B active); best for deep reasoning & hard architecture, 1M ctx.",
        "tools": True,
        "vision": False,
        "tier": "flagship",
    },
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning": {
        "desc": "Compact 30B (3B active) omni-modal reasoning model for lightweight agentic tasks.",
        "tools": True,
        "vision": True,
        "tier": "fast",
    },
    "nvidia/nemotron-3.5-bolt-e4b": {
        "desc": "Ultra-light edge-class MoE (4B active); instant replies & simple tasks.",
        "tools": True,
        "vision": False,
        "tier": "tiny",
    },
    "poolside/laguna-xs-2.1": {
        "desc": "Poolside 33B MoE (3B active), 256K ctx; tuned specifically for agentic coding.",
        "tools": True,
        "vision": False,
        "tier": "coding",
    },
    "thinkingmachines/inkling-2-mini": {
        "desc": "Looped-transformer 26B MoE (~5.4B active); deeper reasoning + vision.",
        "tools": True,
        "vision": True,
        "tier": "reasoning",
    },
    "thinkingmachines/inkling-2-small": {
        "desc": "Lightweight looped-transformer variant for quick reasoning & code checks.",
        "tools": True,
        "vision": False,
        "tier": "fast",
    },
    "moonshotai/kimi-k3.1-pro": {
        "desc": "Flagship Kimi K3.1 Pro, 1M ctx, VLM, tools + thinking (may queue under peak load).",
        "tools": True,
        "vision": True,
        "tier": "flagship",
    },
    "minimaxai/minimax-m3.1-flash": {
        "desc": "MiniMax M3.1 Flash, 1M ctx, VLM; multi-step planning (slower queue/cold-start).",
        "tools": True,
        "vision": True,
        "tier": "heavy",
    },
    "z-ai/glm-5.3-flash": {
        "desc": "GLM-5.3 Flash 320B MoE (18B active); sparse-attention long-context agent model.",
        "tools": True,
        "vision": False,
        "tier": "heavy",
    },
    "stepfun-ai/step-5-preview": {
        "desc": "Step-5 Preview 600B MoE (27B active), 1M ctx; strong SWE & analytical work.",
        "tools": True,
        "vision": False,
        "tier": "heavy",
    },
    "nvidia/ising-calibration-1.5-31b": {
        "desc": "Specialized 31B VLM for quantum calibration & scientific plot evaluation.",
        "tools": True,
        "vision": True,
        "tier": "niche",
    },
    "nvidia/riva-translate-4b-instruct-v2": {
        "desc": "4B multilingual translation model (chat-only, no tool calling).",
        "tools": False,
        "vision": False,
        "tier": "niche",
    },
}


def is_vision_model(model_id: str) -> bool:
    """Return True if model_id is a known vision-language model (VLM)."""
    mid = (model_id or "").strip()
    if mid in NVIDIA_MODELS:
        return bool(NVIDIA_MODELS[mid].get("vision", False))
    low = mid.lower()
    return any(tok in low for tok in ("-vl", "_vl", "vision", "vlm", "omni"))

_SKIP_PATTERNS = (
    "embed",
    "nvclip",
    "safety-guard",
    "topic-control",
    "video-detector",
    "gliner2-pii",
    "decision",
    "pplx-decider",
    "starcoder2",
    "gemma-3-",
    "cosmos-reason2",
)


def _models_url(api_url: str) -> str:
    if "/chat/completions" in api_url:
        return api_url.split("/chat/completions", 1)[0].rstrip("/") + "/models"
    return "https://integrate.api.nvidia.com/v1/models"


def fetch_live_models(api_url: str, api_key: str, include_all: bool = False) -> tuple[list[dict], str | None]:
    """Query NVIDIA /v1/models and merge with curated descriptions."""
    url = _models_url(api_url)
    try:
        res = requests.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=12)
        if res.status_code != 200:
            return get_model_catalog(), f"HTTP {res.status_code}"
        raw = res.json().get("data", [])
    except Exception as e:
        return get_model_catalog(), str(e)

    live_ids = [m.get("id", "") for m in raw if m.get("id")]
    meta_by_id = {m.get("id", ""): m for m in raw if m.get("id")}
    catalog: list[dict] = []
    seen: set[str] = set()

    # Preserve curated ordering first for known models present on provider (or all curated if offline)
    for mid, info in NVIDIA_MODELS.items():
        if not live_ids or mid in meta_by_id:
            catalog.append({"id": mid, **info, "live": mid in meta_by_id})
            seen.add(mid)

    # Append any newly released provider models
    for mid in sorted(live_ids):
        if mid in seen:
            continue
        low = mid.lower()
        if not include_all and any(p in low for p in _SKIP_PATTERNS):
            continue
        m = meta_by_id[mid]
        caps = []
        if m.get("context_window"):
            caps.append(f"{m['context_window'] // 1024}K ctx")
        if m.get("supports_tools"):
            caps.append("tools")
        if m.get("supports_thinking"):
            caps.append("thinking")
        if m.get("supported_endpoints"):
            caps.append(", ".join(m["supported_endpoints"]))
        desc = f"NVIDIA provider model ({', '.join(caps)})" if caps else "NVIDIA provider model"
        catalog.append({
            "id": mid,
            "desc": desc,
            "tools": bool(m.get("supports_tools", True)),
            "vision": bool(m.get("model_type") == "vlm" or is_vision_model(mid)),
            "tier": "live",
            "live": True,
        })
    return catalog, None


def get_model_catalog() -> list[dict]:
    return [{"id": mid, **info, "live": True} for mid, info in NVIDIA_MODELS.items()]


def resolve_model(query: str, catalog: list[dict] | None = None) -> tuple[str | None, str]:
    """Resolve exact ID, 1-based index, or unique substring match."""
    items = catalog or get_model_catalog()
    q = query.strip()
    if not q:
        return None, "empty query"
    if q.isdigit():
        idx = int(q) - 1
        if 0 <= idx < len(items):
            return items[idx]["id"], ""
        return None, f"index {q} out of range (1-{len(items)})"
    for item in items:
        if item["id"].lower() == q.lower():
            return item["id"], ""
    matches = [item["id"] for item in items if q.lower() in item["id"].lower()]
    if len(matches) == 1:
        return matches[0], ""
    if len(matches) > 1:
        return None, f"ambiguous match ({', '.join(matches[:5])})"
    # Allow switching to an arbitrary custom model ID if it contains '/'
    if "/" in q:
        return q, ""
    return None, f"unknown model '{q}'"
