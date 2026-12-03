"""Verify the bundled dashboard entry surfaces and their local dependencies."""

from html.parser import HTMLParser

from money4band.resources import get_path


class DashboardMarkup(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.assets: set[str] = set()

    def handle_starttag(self, tag, attrs) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.add(values["id"])
        if tag in {"script", "img"} and values.get("src"):
            self.assets.add(values["src"])
        if tag == "link" and values.get("rel") in {"stylesheet", "icon"}:
            self.assets.add(values["href"])


def test_dashboard_has_live_status_and_local_assets():
    assets = get_path("assets")
    www = get_path("www")
    page = DashboardMarkup()
    page.feed((www / "index.html").read_text(encoding="utf-8"))

    assert {"overview", "workload-status", "app-directory", "connection-status"} <= (
        page.ids
    )
    assert "/.images/M4B_logo_small.png" in page.assets
    assert "/scripts/dashboard.js" in page.assets
    for asset in page.assets:
        assert asset.startswith("/") and not asset.startswith("//")
        if asset.startswith("/.images/"):
            assert (assets / asset.removeprefix("/.images/")).is_file()
        else:
            assert (www / asset.removeprefix("/")).is_file()
