import sys
import types
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
# playwright ставится отдельно (requirements-cookies.txt), здесь он не нужен
_stub = types.ModuleType("playwright.sync_api")
_stub.sync_playwright = None
sys.modules.setdefault("playwright", types.ModuleType("playwright"))
sys.modules.setdefault("playwright.sync_api", _stub)

import cookie_file  # noqa: E402
import refresh_cookies  # noqa: E402
import seed_cookie_profile  # noqa: E402

YT = ".youtube.com\tTRUE\t/\tTRUE\t1900000000\tVISITOR_INFO1_LIVE\tguest"
IG_OLD = ".instagram.com\tTRUE\t/\tTRUE\t1900000000\tcsrftoken\told"
IG_CSRF = ".instagram.com\tTRUE\t/\tTRUE\t1900000000\tcsrftoken\tnew"
IG_SESSION = "#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t1900000000\tsessionid\tsecret"


def _write(path, *lines):
    path.write_text("# Netscape HTTP Cookie File\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_merge_replaces_only_exported_sites(tmp_path):
    master = _write(tmp_path / "cookies.txt", YT, IG_OLD)
    google = ".youtube.com\tTRUE\t/\tTRUE\t1900000000\tLOGIN_INFO\tpersonal"
    export = _write(tmp_path / "export.txt", IG_CSRF, IG_SESSION, google)

    assert cookie_file.merge(export, master) == {"instagram.com"}

    values = {(r[0], r[5]): r[6] for r in cookie_file.read_cookies(master)}
    assert values == {
        (".youtube.com", "VISITOR_INFO1_LIVE"): "guest",
        (".instagram.com", "csrftoken"): "new",
        (".instagram.com", "sessionid"): "secret",
    }


@pytest.mark.parametrize("lines", [(IG_CSRF,), (YT,), ()])
def test_merge_rejects_useless_export(tmp_path, lines):
    master = _write(tmp_path / "cookies.txt", YT, IG_OLD)
    before = master.read_bytes()
    with pytest.raises(ValueError):
        cookie_file.merge(_write(tmp_path / "export.txt", *lines), master)
    assert master.read_bytes() == before


def test_seed_reads_httponly_sessionid(tmp_path):
    path = _write(tmp_path / "cookies.txt", YT, IG_CSRF, IG_SESSION)
    cookies = seed_cookie_profile._parse_netscape_cookies(path, ("instagram.com",))
    assert {c["name"]: c["domain"] for c in cookies} == {
        "csrftoken": ".instagram.com",
        "sessionid": ".instagram.com",
    }


class _Page:
    def __init__(self, url, names):
        self.url = url
        self.context = types.SimpleNamespace(
            cookies=lambda: [{"name": n, "domain": ".instagram.com"} for n in names]
        )

    def goto(self, *args, **kwargs):
        pass


@pytest.mark.parametrize(
    "url, names, alive",
    [
        ("https://www.instagram.com/", ["sessionid", "ds_user_id", "csrftoken"], True),
        ("https://www.instagram.com/", ["csrftoken", "mid"], False),
        ("https://www.instagram.com/accounts/login/", ["sessionid", "ds_user_id"], False),
        ("https://www.instagram.com/challenge/", ["sessionid", "ds_user_id"], False),
    ],
)
def test_instagram_login_check(url, names, alive):
    site = refresh_cookies.Site("instagram", Path("p"), Path("c"), ("instagram.com",))
    assert site.logged_in(_Page(url, names)) is alive
