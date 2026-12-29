from __future__ import annotations

import httpx

OWLET_ENDPOINTS = (
    ("theowlet.com", "https://theowlet.com/api/v2"),
    ("the-owlet.com", "https://the-owlet.com/api/v2"),
)


async def _balance_at_endpoint(client: httpx.AsyncClient, label: str, url: str, api_key: str) -> dict:
    try:
        response = await client.post(url, data={"key": api_key, "action": "balance"})
    except httpx.TimeoutException:
        return {"label": label, "ok": False, "error": "Request timed out."}
    except httpx.HTTPError:
        return {"label": label, "ok": False, "error": "Could not connect to this endpoint."}

    if response.status_code >= 400:
        return {"label": label, "ok": False, "error": f"HTTP {response.status_code}."}

    try:
        data = response.json()
    except ValueError:
        return {"label": label, "ok": False, "error": "Provider returned a non-JSON response."}

    if not isinstance(data, dict):
        return {"label": label, "ok": False, "error": "Unexpected balance response format."}
    if data.get("error"):
        return {"label": label, "ok": False, "error": str(data["error"])[:250]}
    if data.get("balance") is None:
        return {"label": label, "ok": False, "error": "Response did not contain a balance."}

    return {
        "label": label,
        "ok": True,
        "balance": data.get("balance"),
        "currency": data.get("currency") or "",
    }


async def compare_shared_key_balances(api_key: str) -> list[dict]:
    """Send the same temporary key to both official Owlet balance endpoints.

    The credential is never persisted, logged, or passed to any action other
    than the read-only balance check.
    """
    key = str(api_key or "").strip()
    if len(key) < 8 or len(key) > 500:
        raise ValueError("Invalid API key length.")

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        results = []
        for label, url in OWLET_ENDPOINTS:
            results.append(await _balance_at_endpoint(client, label, url, key))
        return results
