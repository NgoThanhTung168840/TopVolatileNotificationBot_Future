from __future__ import annotations

import time
import unittest

import httpx
from scripts.release_smoke import MAX_RESPONSE_BYTES, _fetch, _validate_response


class ReleaseSmokeHardeningTests(unittest.TestCase):
    def _client(self, response: httpx.Response) -> httpx.Client:
        return httpx.Client(
            base_url="https://fapi.binance.com",
            follow_redirects=False,
            trust_env=False,
            transport=httpx.MockTransport(lambda _request: response),
        )

    def test_d8_smoke_accepts_only_json_success_at_exact_origin(self) -> None:
        request = httpx.Request("GET", "https://fapi.binance.com/fapi/v1/time")
        response = httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"serverTime": 1},
            request=request,
        )
        with self._client(response) as client:
            self.assertEqual(
                _fetch(client, "/fapi/v1/time", time.monotonic() + 1), {"serverTime": 1}
            )

    def test_d8_smoke_rejects_redirect_and_non_json(self) -> None:
        cases = (
            httpx.Response(
                302,
                headers={"location": "https://evil.example/"},
                request=httpx.Request("GET", "https://fapi.binance.com/fapi/v1/time"),
            ),
            httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="no",
                request=httpx.Request("GET", "https://fapi.binance.com/fapi/v1/time"),
            ),
        )
        for response in cases:
            with (
                self.subTest(status=response.status_code, url=str(response.url)),
                self._client(response) as client,
                self.assertRaises(RuntimeError),
            ):
                _fetch(client, "/fapi/v1/time", time.monotonic() + 1)

    def test_d8_smoke_rejects_cross_origin_final_url(self) -> None:
        response = httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={},
            request=httpx.Request("GET", "https://evil.example/fapi/v1/time"),
        )
        with self.assertRaises(RuntimeError):
            _validate_response(response, "/fapi/v1/time")

    def test_d8_smoke_rejects_size_and_exhausted_deadline(self) -> None:
        response = httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=b" " * (MAX_RESPONSE_BYTES + 1),
            request=httpx.Request("GET", "https://fapi.binance.com/fapi/v1/time"),
        )
        with self._client(response) as client, self.assertRaises(RuntimeError):
            _fetch(client, "/fapi/v1/time", time.monotonic() + 1)
        with self._client(response) as client, self.assertRaises(RuntimeError):
            _fetch(client, "/fapi/v1/time", time.monotonic() - 1)
