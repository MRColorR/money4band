"""Tests for the pluggable catalog source interface."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from money4band.apps.sources import (
    CatalogSource,
    LocalSource,
    RemoteSource,
    aggregate_from_sources,
    build_sources,
)
from money4band.core.catalog_store import (
    default_envelope,
    write_entry,
    write_envelope,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def config_with_bundles(tmp_path: Path) -> Path:
    """Create a minimal envelope + a few per-file bundles on disk."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_path = config_dir / "app-config.json"

    envelope = default_envelope()
    # Activate newcomers so we can exercise non-default flags too.
    envelope["categories"]["newcomers"]["active"] = True
    write_envelope(envelope, config_path)

    write_entry(
        {"name": "ALPHA", "app_details": {"docker": "alpha/alpha"}},
        config_path,
        "supported",
    )
    write_entry(
        {"name": "BETA", "app_details": {"docker": "beta/beta"}},
        config_path,
        "supported",
    )
    write_entry(
        {"name": "GAMMA", "app_details": {"docker": "gamma/gamma"}},
        config_path,
        "newcomers",
    )
    write_entry(
        {"name": "OMEGA", "app_details": {"docker": "omega/omega"}},
        config_path,
        "deprecated",
    )
    return config_path


# ---------------------------------------------------------------------------
# LocalSource
# ---------------------------------------------------------------------------


class TestLocalSource:
    def test_type_is_local(self) -> None:
        src = LocalSource(path="catalog")
        assert src.type == "local"

    def test_available_honors_enabled(self) -> None:
        assert LocalSource(path="x").available() is True
        assert LocalSource(path="x", enabled=False).available() is False

    def test_load_resolves_relative_path(self, config_with_bundles: Path) -> None:
        src = LocalSource(path="catalog")
        out = src.load(config_with_bundles)
        names = {e["name"] for e in out["supported"]}
        assert names == {"ALPHA", "BETA"}
        assert [e["name"] for e in out["newcomers"]] == ["GAMMA"]
        assert [e["name"] for e in out["deprecated"]] == ["OMEGA"]

    def test_load_accepts_absolute_path(self, config_with_bundles: Path) -> None:
        abs_catalog = config_with_bundles.parent / "catalog"
        src = LocalSource(path=str(abs_catalog))
        out = src.load(config_with_bundles)
        assert {e["name"] for e in out["supported"]} == {"ALPHA", "BETA"}

    def test_frozen_release_hides_retired_entry_from_old_builtin_catalog(
        self, config_with_bundles: Path, tmp_path: Path, monkeypatch
    ) -> None:
        bundle = tmp_path / "bundle"
        write_entry(
            {"name": "ALPHA", "additional_details": "Removed by the new release"},
            bundle / "config" / "m4b-config.json",
            "deprecated",
        )
        monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

        entries = LocalSource(path="catalog", name="builtin").load(config_with_bundles)

        assert [entry["name"] for entry in entries["supported"]] == ["BETA"]
        assert {entry["name"] for entry in entries["deprecated"]} == {"ALPHA", "OMEGA"}
        assert (config_with_bundles.parent / "catalog/supported/ALPHA.json").is_file()

    def test_load_missing_dir_returns_empty(self, tmp_path: Path) -> None:
        config_path = tmp_path / "config" / "app-config.json"
        config_path.parent.mkdir()
        config_path.write_text("{}")
        src = LocalSource(path="catalog")
        out = src.load(config_path)
        assert out == {"supported": [], "newcomers": [], "deprecated": []}

    def test_load_disabled_returns_empty(self, config_with_bundles: Path) -> None:
        src = LocalSource(path="catalog", enabled=False)
        out = src.load(config_with_bundles)
        assert out == {"supported": [], "newcomers": [], "deprecated": []}


# ---------------------------------------------------------------------------
# RemoteSource
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(
        self,
        status_code: int,
        payload: object | None = None,
        etag: str | None = None,
        raise_json: bool = False,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = {"ETag": etag} if etag else {}
        self._raise_json = raise_json

    def json(self) -> object:
        if self._raise_json:
            raise ValueError("invalid json")
        return self._payload


class _FakeClient:
    """Minimal drop-in for ``httpx.Client`` used by RemoteSource.

    ``responses`` is consumed in order per ``get()`` call; each entry can
    be a ``_FakeResponse`` or an ``Exception`` instance to raise.
    """

    last_headers: dict[str, str] | None = None

    def __init__(self, responses: list) -> None:
        self._responses = list(responses)

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResponse:
        _FakeClient.last_headers = dict(headers or {})
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def _patch_httpx(monkeypatch, responses: list) -> None:
    """Patch ``httpx.Client`` with a fake that yields ``responses``."""
    import httpx

    client_factory = lambda *a, **kw: _FakeClient(responses)  # noqa: E731
    monkeypatch.setattr(httpx, "Client", client_factory)


class TestRemoteSource:
    def _manifest(self) -> dict:
        return {
            "supported": {
                "entries": [{"name": "REMOTEAPP", "compose_config": {"image": "x"}}]
            },
            "newcomers": {"entries": []},
            "deprecated": {"entries": []},
        }

    def test_type_is_remote(self) -> None:
        assert RemoteSource(url="https://example/catalog").type == "remote"

    def test_available_needs_enabled_and_url(self) -> None:
        assert RemoteSource(url="https://x", enabled=True).available() is True
        assert RemoteSource(url="https://x", enabled=False).available() is False
        assert RemoteSource(url="", enabled=True).available() is False

    def test_disabled_yields_empty_and_skips_fetch(self, tmp_path: Path) -> None:
        src = RemoteSource(url="https://x", enabled=False)
        out = src.load(tmp_path / "config.json")
        assert out == {"supported": [], "newcomers": [], "deprecated": []}

    def test_successful_fetch_populates_cache(self, tmp_path, monkeypatch) -> None:
        _patch_httpx(
            monkeypatch,
            [_FakeResponse(200, self._manifest(), etag='W/"abc"')],
        )
        src = RemoteSource(
            url="https://example/catalog",
            enabled=True,
            cache_path="catalog/community",
        )
        out = src.load(tmp_path / "m4b-config.json")
        assert len(out["supported"]) == 1
        assert out["supported"][0]["name"] == "REMOTEAPP"

        cache_dir = tmp_path / "catalog" / "community"
        assert (cache_dir / "supported" / "REMOTEAPP.json").is_file()
        assert (cache_dir / ".etag").read_text(encoding="utf-8").strip() == 'W/"abc"'
        assert (cache_dir / ".fetched_at").is_file()

    def test_sends_if_none_match_header(self, tmp_path, monkeypatch) -> None:
        # Seed a pre-existing etag.
        cache_dir = tmp_path / "catalog" / "community"
        (cache_dir / "supported").mkdir(parents=True)
        (cache_dir / "supported" / "CACHED.json").write_text(
            '{"name": "CACHED", "compose_config": {"image": "y"}}',
            encoding="utf-8",
        )
        (cache_dir / ".etag").write_text('"seed-etag"', encoding="utf-8")

        _patch_httpx(monkeypatch, [_FakeResponse(304)])
        src = RemoteSource(url="https://example/catalog", enabled=True)
        src.load(tmp_path / "m4b-config.json")

        assert _FakeClient.last_headers is not None
        assert _FakeClient.last_headers.get("If-None-Match") == '"seed-etag"'

    def test_304_keeps_cached_entries(self, tmp_path, monkeypatch) -> None:
        cache_dir = tmp_path / "catalog" / "community"
        (cache_dir / "supported").mkdir(parents=True)
        (cache_dir / "supported" / "CACHED.json").write_text(
            '{"name": "CACHED", "compose_config": {"image": "y"}}',
            encoding="utf-8",
        )
        (cache_dir / ".etag").write_text('"etag-1"', encoding="utf-8")

        _patch_httpx(monkeypatch, [_FakeResponse(304)])
        src = RemoteSource(url="https://example/catalog", enabled=True)
        out = src.load(tmp_path / "m4b-config.json")
        assert len(out["supported"]) == 1
        assert out["supported"][0]["name"] == "CACHED"

    def test_fresh_cache_skips_fetch_entirely(self, tmp_path, monkeypatch) -> None:
        """Within MIN_REFRESH_INTERVAL the cache is served with no HTTP."""
        from money4band.apps.remote_cache import touch_fetched_at

        cache_dir = tmp_path / "catalog" / "community"
        (cache_dir / "supported").mkdir(parents=True)
        (cache_dir / "supported" / "CACHED.json").write_text(
            '{"name": "CACHED", "compose_config": {"image": "y"}}',
            encoding="utf-8",
        )
        touch_fetched_at(cache_dir)

        def _explode(*_a, **_k):
            raise AssertionError("network fetch must not happen on fresh cache")

        monkeypatch.setattr("money4band.network.http_client.get_client", _explode)
        src = RemoteSource(url="https://example/catalog", enabled=True)
        out = src.load(tmp_path / "m4b-config.json")
        assert out["supported"][0]["name"] == "CACHED"

    def test_empty_cache_ignores_stale_etag_and_fetches_full_manifest(
        self, tmp_path, monkeypatch
    ) -> None:
        cache_dir = tmp_path / "catalog" / "community"
        cache_dir.mkdir(parents=True)
        (cache_dir / ".etag").write_text('"etag-1"', encoding="utf-8")

        _patch_httpx(
            monkeypatch,
            [_FakeResponse(200, self._manifest(), etag='"etag-2"')],
        )
        src = RemoteSource(url="https://example/catalog", enabled=True)
        out = src.load(tmp_path / "m4b-config.json")

        assert _FakeClient.last_headers is not None
        assert _FakeClient.last_headers.get("If-None-Match") is None
        assert [e["name"] for e in out["supported"]] == ["REMOTEAPP"]
        assert (cache_dir / "supported" / "REMOTEAPP.json").is_file()
        assert (cache_dir / ".etag").read_text(encoding="utf-8").strip() == '"etag-2"'

    def test_network_failure_falls_back_to_cache(self, tmp_path, monkeypatch) -> None:
        import httpx

        cache_dir = tmp_path / "catalog" / "community"
        (cache_dir / "supported").mkdir(parents=True)
        (cache_dir / "supported" / "OFFLINE.json").write_text(
            '{"name": "OFFLINE", "compose_config": {"image": "z"}}',
            encoding="utf-8",
        )

        _patch_httpx(monkeypatch, [httpx.ConnectError("boom")])
        src = RemoteSource(url="https://example/catalog", enabled=True)
        out = src.load(tmp_path / "m4b-config.json")
        assert [e["name"] for e in out["supported"]] == ["OFFLINE"]

    def test_non_200_status_uses_cache(self, tmp_path, monkeypatch) -> None:
        _patch_httpx(monkeypatch, [_FakeResponse(503)])
        src = RemoteSource(url="https://example/catalog", enabled=True)
        out = src.load(tmp_path / "m4b-config.json")
        # No cache seeded - empty result but no raise.
        assert out == {"supported": [], "newcomers": [], "deprecated": []}

    def test_invalid_json_uses_cache(self, tmp_path, monkeypatch) -> None:
        _patch_httpx(monkeypatch, [_FakeResponse(200, raise_json=True)])
        src = RemoteSource(url="https://example/catalog", enabled=True)
        out = src.load(tmp_path / "m4b-config.json")
        assert out == {"supported": [], "newcomers": [], "deprecated": []}

    def test_refresh_replaces_stale_entries(self, tmp_path, monkeypatch) -> None:
        cache_dir = tmp_path / "catalog" / "community"
        (cache_dir / "supported").mkdir(parents=True)
        (cache_dir / "supported" / "OLD.json").write_text(
            '{"name": "OLD"}', encoding="utf-8"
        )

        _patch_httpx(monkeypatch, [_FakeResponse(200, self._manifest(), etag='"new"')])
        src = RemoteSource(url="https://example/catalog", enabled=True)
        src.load(tmp_path / "m4b-config.json")

        assert not (cache_dir / "supported" / "OLD.json").exists()
        assert (cache_dir / "supported" / "REMOTEAPP.json").is_file()


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


class TestBuildSources:
    def test_builds_local(self) -> None:
        env = {
            "catalog_sources": [
                {
                    "type": "local",
                    "path": "catalog",
                    "default_source": "builtin",
                    "enabled": True,
                }
            ]
        }
        sources = build_sources(env, "/tmp/app-config.json")
        assert len(sources) == 1
        assert isinstance(sources[0], LocalSource)
        assert sources[0].default_source == "builtin"
        assert sources[0].enabled is True

    def test_builds_remote(self) -> None:
        env = {
            "catalog_sources": [
                {
                    "type": "remote",
                    "url": "https://example/catalog",
                    "default_source": "community",
                    "enabled": False,
                    "timeout": 10,
                }
            ]
        }
        sources = build_sources(env, "/tmp/app-config.json")
        assert len(sources) == 1
        rs = sources[0]
        assert isinstance(rs, RemoteSource)
        assert rs.url == "https://example/catalog"
        assert rs.timeout == 10.0
        assert rs.default_source == "community"
        assert rs.enabled is False

    def test_skips_unknown_types(self) -> None:
        env = {
            "catalog_sources": [
                {"type": "git", "url": "https://x"},
                {"type": "local", "path": "p"},
            ]
        }
        sources = build_sources(env, "/tmp/c.json")
        assert len(sources) == 1
        assert isinstance(sources[0], LocalSource)

    def test_skips_incomplete_declarations(self) -> None:
        env = {
            "catalog_sources": [
                {"type": "local"},  # missing path
                {"type": "remote"},  # missing url
                "not-a-dict",
            ]
        }
        assert build_sources(env, "/tmp/c.json") == []

    def test_empty_envelope_yields_no_sources(self) -> None:
        assert build_sources({}, "/tmp/c.json") == []


# ---------------------------------------------------------------------------
# aggregate_from_sources
# ---------------------------------------------------------------------------


class TestAggregateFromSources:
    @pytest.mark.parametrize("old_category", ["newcomers", "deprecated"])
    def test_promotion_drops_old_remote_category_entry(
        self, tmp_path: Path, config_with_bundles: Path, old_category: str
    ) -> None:
        remote = tmp_path / "previous_catalog"
        (remote / old_category).mkdir(parents=True)
        (remote / old_category / "ALPHA.json").write_text(
            json.dumps({"name": "alpha", "app_details": {"docker": "old/alpha"}})
        )
        envelope = json.loads(config_with_bundles.read_text())
        envelope["catalog_sources"].append(
            {"type": "local", "path": str(remote), "enabled": True}
        )
        result = aggregate_from_sources(envelope, config_with_bundles)
        occurrences = [
            (category, entry)
            for category in ("supported", "newcomers", "deprecated")
            for entry in result[category]["entries"]
            if entry["name"].casefold() == "alpha"
        ]
        assert len(occurrences) == 1
        assert occurrences[0][0] == "supported"
        assert occurrences[0][1]["app_details"]["docker"] == "alpha/alpha"

    def test_inline_entries_are_unique_across_categories(self, tmp_path: Path) -> None:
        envelope = {
            "categories": {
                "supported": {"active": True, "entries": [{"name": "ALPHA"}]},
                "deprecated": {"active": True, "entries": [{"name": "alpha"}]},
            }
        }
        result = aggregate_from_sources(envelope, tmp_path / "app-config.json")
        assert result["supported"]["entries"] == [
            {"name": "ALPHA", "_source": "builtin"}
        ]
        assert result["deprecated"]["entries"] == []

    def test_single_local_matches_direct_read(self, config_with_bundles: Path) -> None:
        envelope = json.loads(config_with_bundles.read_text())
        result = aggregate_from_sources(envelope, config_with_bundles)

        assert result["app_config_version"] == 2.0
        assert result["supported"]["active"] is True
        assert result["newcomers"]["active"] is True
        assert result["deprecated"]["active"] is False
        assert {e["name"] for e in result["supported"]["entries"]} == {
            "ALPHA",
            "BETA",
        }
        assert [e["name"] for e in result["newcomers"]["entries"]] == ["GAMMA"]
        assert [e["name"] for e in result["deprecated"]["entries"]] == ["OMEGA"]
        # catalog_sources preserved for API exposure
        assert "catalog_sources" in result

    def test_skips_disabled_sources(self, config_with_bundles: Path) -> None:
        envelope = json.loads(config_with_bundles.read_text())
        envelope["catalog_sources"][0]["enabled"] = False
        result = aggregate_from_sources(envelope, config_with_bundles)
        assert result["supported"]["entries"] == []
        assert result["newcomers"]["entries"] == []
        assert result["deprecated"]["entries"] == []

    def test_first_source_wins_on_duplicate(
        self, tmp_path: Path, config_with_bundles: Path
    ) -> None:
        # Build a second local catalog that also declares ALPHA with a
        # different image; the first (config_with_bundles) should win.
        alt_catalog = tmp_path / "alt_catalog"
        (alt_catalog / "supported").mkdir(parents=True)
        (alt_catalog / "newcomers").mkdir()
        (alt_catalog / "deprecated").mkdir()
        (alt_catalog / "supported" / "ALPHA.json").write_text(
            json.dumps({"name": "ALPHA", "app_details": {"docker": "override/alpha"}})
        )
        (alt_catalog / "supported" / "DELTA.json").write_text(
            json.dumps({"name": "DELTA", "app_details": {"docker": "delta/delta"}})
        )

        envelope = json.loads(config_with_bundles.read_text())
        envelope["catalog_sources"].append(
            {
                "type": "local",
                "path": str(alt_catalog),
                "default_source": "community",
                "enabled": True,
            }
        )
        result = aggregate_from_sources(envelope, config_with_bundles)
        names = [e["name"] for e in result["supported"]["entries"]]
        # ALPHA comes from primary source; DELTA appended from secondary
        assert names == ["ALPHA", "BETA", "DELTA"]
        alpha = next(e for e in result["supported"]["entries"] if e["name"] == "ALPHA")
        assert alpha["app_details"]["docker"] == "alpha/alpha"

    def test_source_load_failure_is_isolated(
        self, config_with_bundles: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(self, config_path):  # type: ignore[no-untyped-def]
            raise RuntimeError("kaboom")

        monkeypatch.setattr(LocalSource, "load", boom)
        envelope = json.loads(config_with_bundles.read_text())
        # Should not raise - just log and return empty categories.
        result = aggregate_from_sources(envelope, config_with_bundles)
        assert result["supported"]["entries"] == []

    def test_remote_stub_contributes_nothing(self, config_with_bundles: Path) -> None:
        envelope = json.loads(config_with_bundles.read_text())
        envelope["catalog_sources"].append(
            {
                "type": "remote",
                "url": "https://example/catalog",
                "default_source": "community",
                "enabled": True,
            }
        )
        result = aggregate_from_sources(envelope, config_with_bundles)
        # Remote stub is never available -> identical to local-only.
        assert {e["name"] for e in result["supported"]["entries"]} == {
            "ALPHA",
            "BETA",
        }


# ---------------------------------------------------------------------------
# Loader integration
# ---------------------------------------------------------------------------


class TestLoaderIntegration:
    def test_origin_is_assigned_by_loader_and_shared_with_typed_api_readers(
        self, config_with_bundles: Path, tmp_path: Path
    ) -> None:
        from money4band.api._deps import is_managed_by_m4b, resolve_source
        from money4band.core.loader import (
            load_app_config_with_overlays,
            load_catalog_entries,
        )

        remote = tmp_path / "other"
        (remote / "supported").mkdir(parents=True)
        raw = {"name": "DELTA", "_source": "builtin"}
        (remote / "supported" / "DELTA.json").write_text(json.dumps(raw))
        envelope = json.loads(config_with_bundles.read_text())
        envelope["catalog_sources"].append(
            {
                "name": "community",
                "type": "local",
                "path": str(remote),
                "enabled": True,
            }
        )
        write_envelope(envelope, config_with_bundles)
        config = load_app_config_with_overlays(str(config_with_bundles))
        entries = {entry["name"]: entry for entry in config["supported"]["entries"]}
        assert entries["ALPHA"]["_source"] == "builtin"
        assert entries["DELTA"]["_source"] == "community"
        assert resolve_source(entries["DELTA"]) == "community"
        assert not is_managed_by_m4b("supported", resolve_source(entries["DELTA"]))
        assert json.loads((remote / "supported" / "DELTA.json").read_text()) == raw
        typed = {entry.id: entry for entry in load_catalog_entries(config)}
        assert typed["DELTA"].source == "community"

    def test_loader_uses_source_aggregation(self, config_with_bundles: Path) -> None:
        from money4band.core.loader import load_app_config_with_overlays

        config = load_app_config_with_overlays(str(config_with_bundles))
        assert {e["name"] for e in config["supported"]["entries"]} == {
            "ALPHA",
            "BETA",
        }
        assert config["supported"]["active"] is True
        assert config["newcomers"]["active"] is True


class TestAbstractBase:
    def test_cannot_instantiate(self) -> None:
        with pytest.raises(TypeError):
            CatalogSource(name="x", default_source="builtin")  # type: ignore[abstract]


@pytest.mark.parametrize(
    "details",
    [
        {
            "ip_policy": {
                "proxy": False,
                "local_note": "keep",
                "proxy_reviewed": "undocumented",
            }
        },
        None,
        "older malformed entry",
    ],
)
def test_frozen_builtin_refreshes_policy_and_earnings_without_touching_local_catalog(
    config_with_bundles, tmp_path, monkeypatch, details
):
    installed = write_entry(
        {
            "name": "ALPHA",
            "compose_config": {"image": "local/custom:1"},
            "app_details": details,
        },
        config_with_bundles,
        "supported",
    )
    local_bytes = installed.read_bytes()
    bundle = tmp_path / "bundle"
    write_entry(
        {
            "name": "ALPHA",
            "compose_config": {"image": "example/provider:2"},
            "app_details": {
                "ip_policy": {
                    "proxy": "undocumented",
                    "proxy_supported": False,
                    "proxy_reviewed": "2026-12-05",
                },
                "earnings": {"min_payout": "$5"},
                "last_verified": "2026-12-05",
            },
        },
        bundle / "config" / "m4b-config.json",
        "supported",
    )
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    alpha = LocalSource(path="catalog", name="builtin").load(config_with_bundles)[
        "supported"
    ][0]

    assert alpha["compose_config"]["image"] == "local/custom:1"
    assert alpha["app_details"]["ip_policy"]["proxy_supported"] is False
    if isinstance(details, dict):
        assert alpha["app_details"]["ip_policy"]["local_note"] == "keep"
    assert alpha["app_details"]["earnings"]["min_payout"] == "$5"
    assert installed.read_bytes() == local_bytes


@pytest.mark.parametrize("custom", [False, True])
def test_frozen_urnetwork_upgrades_only_the_legacy_builtin_mount(
    config_with_bundles, tmp_path, monkeypatch, custom
):
    shipped_path = (
        Path(__file__).resolve().parents[1] / "config/catalog/supported/URNETWORK.json"
    )
    shipped = json.loads(shipped_path.read_text(encoding="utf-8"))
    compose = {
        "image": shipped["compose_config"]["image"],
        "volumes": [".data/.urnetwork:/root/.urnetwork"],
        "command": "provide",
        "mem_limit": "32m",
        "healthcheck": {
            "test": ["CMD-SHELL", "pgrep -f community || exit 1"],
            "interval": "30s",
        },
    }
    if custom:
        compose["entrypoint"] = ["custom-provider"]
    installed = write_entry(
        {"name": "URNETWORK", "compose_config": compose},
        config_with_bundles,
        "supported",
    )
    before = installed.read_bytes()
    bundle = tmp_path / "bundle"
    write_entry(shipped, bundle / "config/m4b-config.json", "supported")
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    updated = LocalSource(path="catalog", name="builtin").load(config_with_bundles)[
        "supported"
    ]
    app = next(entry for entry in updated if entry["name"] == "URNETWORK")
    if custom:
        assert app["compose_config"] == compose
    else:
        assert app["compose_config"]["volumes"] == shipped["compose_config"]["volumes"]
        assert app["compose_config"]["mem_limit"] == "32m"
        assert app["compose_config"]["healthcheck"]["interval"] == "30s"
        assert (
            app["compose_config"]["healthcheck"]["test"]
            == shipped["compose_config"]["healthcheck"]["test"]
        )
        assert "setup --no-service" in app["flags"]["manual"]["instructions"]
    assert installed.read_bytes() == before
