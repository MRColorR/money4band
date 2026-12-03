import builtins

from money4band.apps.setup import _choose_connection
from tests.test_proxy_policy import _entry


def test_filter_back_can_change_to_direct_without_losing_saved_proxy(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "proxies.txt").write_text("socks5://127.0.0.1:10080\n")
    answers = iter(["p", "", "r", "v", "/back", "/back", "/back", "d"])
    monkeypatch.setattr(builtins, "input", lambda *_: next(answers))
    monkeypatch.setattr(
        "money4band.apps.setup.validate_proxy_list", lambda *_, **__: []
    )
    catalog = {
        "supported": {"active": True, "entries": [_entry("BLOCKED", {"proxy": False})]}
    }

    assert _choose_connection(catalog, {"enabled": False}) == ([], "mixed", "all")
    assert (tmp_path / "proxies.txt").is_file()
