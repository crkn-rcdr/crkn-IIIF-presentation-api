import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from utils import get_manifest_conn as manifest_mod


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"{}"):
        self.status = status
        self._body = body

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.closed = False
        self.calls = []

    def get(self, url, headers=None, ssl=False):
        self.calls.append((url, dict(headers or {})))
        resp = self._responses.pop(0)
        return _AsyncContextOrAwaitable(resp)


class _AsyncContextOrAwaitable:
    """Supports both `resp = await session.get(...)` and `async with session.get(...) as resp:`."""

    def __init__(self, resp):
        self._resp = resp

    def __await__(self):
        async def _coro():
            return self._resp

        return _coro().__await__()

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, exc_type, exc, tb):
        return False


def make_request(session, token="tok-1", storage_url="https://swift.example/v1/AUTH_crkn"):
    state = SimpleNamespace(
        swift_session=session,
        swift_token=token,
        swift_storage_url=storage_url,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


class TestGetManifestConn(unittest.IsolatedAsyncioTestCase):
    async def test_returns_manifest_json_on_200(self):
        payload = {"id": "https://www2-iiif-pres.canadiana.ca/manifest/69429/m0test", "type": "Manifest"}
        session = FakeSession([FakeResponse(200, json.dumps(payload).encode())])
        req = make_request(session)

        with patch.object(manifest_mod, "container_name", "IIIF"):
            res = await manifest_mod.get_manifest_conn("69429/m0test", req)

        self.assertEqual(res.status_code, 200)
        self.assertEqual(json.loads(res.body), payload)
        self.assertEqual(session.calls[0][0], "https://swift.example/v1/AUTH_crkn/IIIF/69429/m0test/manifest.json")

    async def test_raises_404_when_manifest_not_found(self):
        session = FakeSession([FakeResponse(404, b"Not Found")])
        req = make_request(session)

        with patch.object(manifest_mod, "container_name", "IIIF"):
            with self.assertRaises(HTTPException) as ctx:
                await manifest_mod.get_manifest_conn("69429/m0missing", req)

        self.assertEqual(ctx.exception.status_code, 404)

    async def test_reauthenticates_and_retries_on_401(self):
        payload = {"id": "https://www2-iiif-pres.canadiana.ca/manifest/69429/m0retry", "type": "Manifest"}
        session = FakeSession([
            FakeResponse(401, b"Unauthorized"),
            FakeResponse(200, json.dumps(payload).encode()),
        ])
        req = make_request(session, token="expired-token")

        with patch.object(manifest_mod, "container_name", "IIIF"), \
             patch.object(manifest_mod, "initialize_swift", new=AsyncMock(return_value=("fresh-token", "https://swift.example/v1/AUTH_crkn"))):
            res = await manifest_mod.get_manifest_conn("69429/m0retry", req)

        self.assertEqual(res.status_code, 200)
        self.assertEqual(json.loads(res.body), payload)
        self.assertEqual(req.app.state.swift_token, "fresh-token")
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[1][1]["X-Auth-Token"], "fresh-token")

    async def test_raises_502_on_invalid_json_body(self):
        session = FakeSession([FakeResponse(200, b"not-valid-json{")])
        req = make_request(session)

        with patch.object(manifest_mod, "container_name", "IIIF"):
            with self.assertRaises(HTTPException) as ctx:
                await manifest_mod.get_manifest_conn("69429/m0badjson", req)

        self.assertEqual(ctx.exception.status_code, 502)

    async def test_raises_503_when_swift_auth_fails(self):
        session = FakeSession([])
        req = make_request(session, token=None, storage_url=None)

        with patch.object(manifest_mod, "initialize_swift", new=AsyncMock(side_effect=RuntimeError("auth down"))):
            with self.assertRaises(HTTPException) as ctx:
                await manifest_mod.get_manifest_conn("69429/m0authfail", req)

        self.assertEqual(ctx.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
