from __future__ import annotations

import pytest

from app import owlet_api_tester as tester


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, *, data):
        self.calls.append((url, data))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.mark.asyncio
async def test_same_key_is_sent_to_both_balance_endpoints(monkeypatch):
    client = FakeClient([
        FakeResponse(payload={"balance": "12.50", "currency": "USD"}),
        FakeResponse(payload={"balance": "12.50", "currency": "USD"}),
    ])
    monkeypatch.setattr(tester.httpx, "AsyncClient", lambda **kwargs: client)

    results = await tester.compare_shared_key_balances("temporary-test-key")

    assert len(results) == 2
    assert all(result["ok"] for result in results)
    assert [call[0] for call in client.calls] == [url for _, url in tester.OWLET_ENDPOINTS]
    assert all(call[1] == {"key": "temporary-test-key", "action": "balance"} for call in client.calls)


@pytest.mark.asyncio
async def test_endpoint_failures_are_reported_independently(monkeypatch):
    client = FakeClient([
        FakeResponse(status_code=404),
        FakeResponse(payload={"balance": "7", "currency": "USD"}),
    ])
    monkeypatch.setattr(tester.httpx, "AsyncClient", lambda **kwargs: client)

    results = await tester.compare_shared_key_balances("temporary-test-key")

    assert results[0]["ok"] is False
    assert results[0]["error"] == "HTTP 404."
    assert results[1]["ok"] is True
    assert results[1]["balance"] == "7"


@pytest.mark.asyncio
async def test_provider_error_does_not_count_as_success(monkeypatch):
    client = FakeClient([FakeResponse(payload={"error": "Invalid API key"}), FakeResponse(payload={"balance": "2"})])
    monkeypatch.setattr(tester.httpx, "AsyncClient", lambda **kwargs: client)

    results = await tester.compare_shared_key_balances("temporary-test-key")

    assert results[0]["ok"] is False
    assert results[0]["error"] == "Invalid API key"
    assert results[1]["ok"] is True


def test_rejects_invalid_key_length():
    with pytest.raises(ValueError):
        import asyncio
        asyncio.run(tester.compare_shared_key_balances("short"))
