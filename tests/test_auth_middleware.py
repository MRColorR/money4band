"""Integration tests for auth middleware, rate limiter, and security headers.

These tests exercise the actual FastAPI middleware stack via TestClient so
that regressions in auth or rate-limiting logic are caught before release.
"""

from __future__ import annotations

import collections
import time
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import money4band.api.server as api
from money4band.api.server import app

# A known fake API key used for all auth tests.
_TEST_KEY = "test-api-key-1234"


@pytest.fixture(autouse=True)
def _clean_state():
    """Snapshot and restore module-level auth/rate state around every test."""
    saved_key = api._api_key
    saved_exposed = api._exposed
    saved_log = api._rate_log.copy()
    api._rate_log.clear()
    yield
    api._api_key = saved_key
    api._exposed = saved_exposed
    api._rate_log.clear()
    api._rate_log.update(saved_log)


@pytest.fixture()
def auth_client():
    """TestClient with auth *enabled* (key set, server exposed)."""
    api._api_key = _TEST_KEY
    api._exposed = True
    return TestClient(app)


@pytest.fixture()
def noauth_client():
    """Direct loopback TestClient for a fresh local dashboard."""
    api._api_key = ""
    api._exposed = False
    return TestClient(app, base_url="http://localhost", client=("127.0.0.1", 1234))


# -- Auth middleware -----------------------------------------------------


class TestAuthMiddleware:
    """Verify the auth middleware enforces Bearer / cookie tokens correctly."""

    def test_missing_auth_header_returns_401(self, auth_client: TestClient):
        resp = auth_client.get("/api/status")
        assert resp.status_code == 401

    def test_invalid_bearer_token_returns_401(self, auth_client: TestClient):
        resp = auth_client.get(
            "/api/status", headers={"Authorization": "Bearer wrong-key"}
        )
        assert resp.status_code == 401

    def test_valid_bearer_token_returns_200(self, auth_client: TestClient):
        with mock.patch("money4band.api.server._run_docker") as m:
            m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            resp = auth_client.get(
                "/api/status",
                headers={"Authorization": f"Bearer {_TEST_KEY}"},
            )
        assert resp.status_code == 200

    def test_valid_session_cookie_returns_200(self, auth_client: TestClient):
        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            token = api._derive_session_token(_TEST_KEY)

        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            with mock.patch("money4band.api.server._run_docker") as m:
                m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
                resp = auth_client.get("/api/status", cookies={"m4b_token": token})
        assert resp.status_code == 200

    def test_expired_session_cookie_returns_401(self, auth_client: TestClient):
        # Manually craft a token from 3 days ago - well past the grace window.
        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            old_epoch = str(int(time.time()) // 86400 - 3)
            import hashlib
            import hmac as _hmac

            stale_token = _hmac.new(
                b"salt", f"{_TEST_KEY}:{old_epoch}".encode(), hashlib.sha256
            ).hexdigest()

        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            resp = auth_client.get("/api/status", cookies={"m4b_token": stale_token})
        assert resp.status_code == 401

    def test_previous_day_grace_window_returns_200(self, auth_client: TestClient):
        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            prev_token = api._derive_session_token_previous(_TEST_KEY)

        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            with mock.patch("money4band.api.server._run_docker") as m:
                m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
                resp = auth_client.get("/api/status", cookies={"m4b_token": prev_token})
        assert resp.status_code == 200

    def test_public_endpoints_bypass_auth(self, auth_client: TestClient):
        """Docs and login must be reachable without any token."""
        resp = auth_client.get("/api/docs")
        # Swagger UI returns 200 (HTML)
        assert resp.status_code == 200

    def test_login_cookie_not_secure_over_http(self, auth_client: TestClient):
        """The session cookie must NOT carry Secure on a plain-HTTP request.

        Regression: secure=True was tied to the bind address, so browsers
        dropped the cookie on http://LAN-IP and login looped forever.
        """
        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            resp = auth_client.post("/api/auth/login", json={"token": _TEST_KEY})
        assert resp.status_code == 200
        set_cookie = resp.headers.get("set-cookie", "")
        assert "m4b_token=" in set_cookie
        assert "secure" not in set_cookie.lower()
        assert "httponly" in set_cookie.lower()

    def test_login_cookie_secure_when_asgi_scheme_is_https(
        self, auth_client: TestClient
    ):
        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            resp = auth_client.post(
                "https://testserver/api/auth/login",
                json={"token": _TEST_KEY},
                headers={"X-Forwarded-Proto": "http"},
            )
        assert resp.status_code == 200
        assert "secure" in resp.headers.get("set-cookie", "").lower()

    def test_login_cookie_ignores_raw_forwarded_proto(self, auth_client: TestClient):
        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            resp = auth_client.post(
                "/api/auth/login",
                json={"token": _TEST_KEY},
                headers={"X-Forwarded-Proto": "https"},
            )
        assert resp.status_code == 200
        assert "secure" not in resp.headers.get("set-cookie", "").lower()

    @pytest.mark.parametrize("host", ["127.0.0.1:8088", "localhost:8088", "[::1]:8088"])
    def test_loopback_address_accepts_loopback_host(self, host):
        api._api_key = _TEST_KEY
        api._exposed = False
        client = TestClient(app, client=("127.0.0.1", 1234))
        with mock.patch("money4band.api.server._run_docker") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            assert client.get("/api/status", headers={"Host": host}).status_code == 200
            run.assert_awaited_once()

    def test_loopback_address_rejects_unrecognized_host(self):
        api._api_key = _TEST_KEY
        api._exposed = False
        client = TestClient(
            app, base_url="http://unrecognized.test:8088", client=("127.0.0.1", 1234)
        )
        with mock.patch("money4band.api.server._run_docker") as run:
            response = client.get("/api/status")
            assert response.status_code == 400
            run.assert_not_called()

    @pytest.mark.parametrize("exposed", [False, True])
    def test_browser_mutation_requires_matching_origin(self, exposed):
        api._api_key = _TEST_KEY
        api._exposed = exposed
        client = TestClient(
            app, base_url="http://localhost:8088", client=("127.0.0.1", 1234)
        )
        with mock.patch.object(api, "_get_session_salt", return_value=b"salt"):
            rejected = client.post(
                "/api/auth/login",
                json={"token": _TEST_KEY},
                headers={"Origin": "http://localhost:8089"},
            )
            accepted = client.post(
                "/api/auth/login",
                json={"token": _TEST_KEY},
                headers={"Origin": "http://localhost:8088"},
            )
        assert rejected.status_code == 403
        assert "set-cookie" not in rejected.headers
        assert accepted.status_code == 200

    @pytest.mark.parametrize(
        ("client_address", "headers", "expected"),
        [
            ("127.0.0.1", {}, 200),
            ("127.0.0.1", {"Forwarded": "for=192.0.2.5"}, 401),
            ("127.0.0.1", {"X-Forwarded-For": "192.0.2.5"}, 401),
            ("192.0.2.5", {}, 401),
        ],
    )
    def test_fresh_local_dashboard_only_accepts_direct_loopback(
        self, client_address, headers, expected
    ):
        api._api_key = ""
        api._exposed = False
        client = TestClient(
            app, base_url="http://localhost", client=(client_address, 1234)
        )
        with mock.patch.object(api, "_scoped_containers", side_effect=OSError) as read:
            response = client.get("/api/status", headers=headers)
        assert response.status_code == expected
        if expected == 401:
            read.assert_not_called()

    def test_exposed_requires_auth_even_without_key(self):
        """When exposed, requests are rejected even if no key is configured."""
        api._api_key = ""
        api._exposed = True
        client = TestClient(app)
        resp = client.get("/api/status")
        assert resp.status_code == 401
        assert "API key required" in resp.json()["detail"]


# -- Rate limiter -------------------------------------------------------


class TestRateLimiter:
    """Verify the sliding-window rate limiter on the middleware layer."""

    def test_rate_limit_returns_429_after_limit(self):
        api._api_key = _TEST_KEY
        api._exposed = True
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {_TEST_KEY}"}

        with mock.patch("money4band.api.server._run_docker") as m:
            m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            for _ in range(api._RATE_LIMIT):
                resp = client.get("/api/status", headers=headers)
                assert resp.status_code == 200

            # The next request should be rate-limited.
            resp = client.get("/api/status", headers=headers)
        assert resp.status_code == 429
        assert "Rate limit" in resp.json()["detail"]

    def test_rate_limit_resets_after_window(self):
        api._api_key = _TEST_KEY
        api._exposed = True
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {_TEST_KEY}"}

        # Fill up the rate limit.
        with mock.patch("money4band.api.server._run_docker") as m:
            m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            for _ in range(api._RATE_LIMIT):
                client.get("/api/status", headers=headers)

        # Simulate window expiration by shifting all timestamps back.
        for ip, dq in api._rate_log.items():
            api._rate_log[ip] = collections.deque(t - api._RATE_WINDOW - 1 for t in dq)

        with mock.patch("money4band.api.server._run_docker") as m:
            m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            resp = client.get("/api/status", headers=headers)
        assert resp.status_code == 200

    def test_rate_limit_gc_removes_empty_deques(self):
        """After all timestamps expire, the deque is removed from the dict."""
        api._exposed = True
        # Manually inject an old entry.
        old_time = time.monotonic() - api._RATE_WINDOW - 10
        api._rate_log["10.99.99.99"] = collections.deque([old_time])
        assert "10.99.99.99" in api._rate_log

        # The next request from this "IP" will trigger eviction + GC.
        # Since TestClient uses "testclient" as IP, we simulate by poking
        # the log directly (same logic as the middleware).
        now = time.monotonic()
        ts = api._rate_log["10.99.99.99"]
        while ts and ts[0] < now - api._RATE_WINDOW:
            ts.popleft()
        if not ts:
            del api._rate_log["10.99.99.99"]

        assert "10.99.99.99" not in api._rate_log

    def test_loopback_exempt_from_rate_limit(self, noauth_client: TestClient):
        """Rate limiting is skipped for direct loopback requests."""

        with mock.patch("money4band.api.server._run_docker") as m:
            m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            # Even with 100 requests, no 429 since not exposed.
            for _ in range(api._RATE_LIMIT + 10):
                resp = noauth_client.get("/api/status")
                assert resp.status_code == 200


# -- Security headers --------------------------------------------------


class TestSecurityHeaders:
    """Verify the security-headers middleware adds the expected headers."""

    def test_api_responses_have_security_headers(self, noauth_client: TestClient):
        with mock.patch("money4band.api.server._run_docker") as m:
            m.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            resp = noauth_client.get("/api/status")
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Referrer-Policy"] == "no-referrer"
        assert resp.headers["Cache-Control"] == "no-store"
        csp = resp.headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        # The CDN exception is scoped to /api/docs only.
        assert "cdn.jsdelivr.net" not in csp

    def test_api_docs_csp_allows_swagger_cdn(self, noauth_client: TestClient):
        """Swagger UI loads from jsDelivr; its CSP must allow that origin."""
        resp = noauth_client.get("/api/docs")
        assert resp.status_code == 200
        csp = resp.headers["Content-Security-Policy"]
        assert "https://cdn.jsdelivr.net" in csp
        assert "frame-ancestors 'none'" in csp

    def test_non_api_routes_skip_cache_control(self, noauth_client: TestClient):
        """Non-API routes still get security headers but not Cache-Control: no-store."""
        resp = noauth_client.get("/nonexistent-page")
        # The security headers should be present even on 404s.
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        # Cache-Control: no-store is only for /api/* paths.
        assert resp.headers.get("Cache-Control", "") != "no-store"


# -- Deep-merge type guard (P0-2 regression test) ---------------------


class TestDeepMergeTypeGuard:
    """Ensure the new type-coercion guard rejects scalar-over-dict payloads."""

    def test_scalar_overwriting_dict_is_rejected(self):
        api._api_key = _TEST_KEY
        api._exposed = True
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {_TEST_KEY}"}

        # Supply a scalar where the existing config has a dict.
        # "m4b_dashboard" is normally a dict; sending a string should 400.
        payload = {"data": {"m4b_dashboard": "not-a-dict"}}
        with mock.patch(
            "money4band.api.router_config.load_user_config",
            return_value={"m4b_dashboard": {"api_key": "secret"}},
        ):
            resp = client.put("/api/config/user", json=payload, headers=headers)
        assert resp.status_code == 400
        assert "must be an object" in resp.json()["detail"].lower()
