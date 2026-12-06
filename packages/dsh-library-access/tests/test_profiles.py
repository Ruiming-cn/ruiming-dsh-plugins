"""Profile parsing, URL rewriting, login checks and institution choice."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))

import profiles  # noqa: E402

# Frozen copies of the hard-coded SCNU logic of dsh-scnu-access 0.1.1; the built-in profile must reproduce it.
LEGACY_VPN_SUFFIX = "-s.libvpn.scnu.edu.cn:20080"


def legacy_vpn_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc.replace(".", "-") + LEGACY_VPN_SUFFIX
    return urllib.parse.urlunsplit((parts.scheme or "https", host, parts.path or "/", parts.query, ""))


def legacy_is_vpn(url: str) -> bool:
    return "libvpn.scnu.edu.cn" in url


def legacy_carsi_logged_in(url: str) -> bool:
    return "ds.carsi.edu.cn" in url and "/login" not in url and "Shibboleth.sso" not in url


def legacy_vpn_logged_in(url: str, text: str) -> bool:
    return "#!/login" not in url and "密码" not in text


PUBLISHER_URLS = [
    "https://ieeexplore.ieee.org/document/9123456",
    "https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber=9123456",
    "http://www.sciencedirect.com/science/article/pii/S0010482520301234",
    "https://link.springer.com/article/10.1007/s10462-020-09854-1#Sec1",
    "https://example.com",
]

VALID = {
    "id": "example-u",
    "name": "Example University",
    "searchName": "Example University",
    "home": "https://library.example.edu/",
    "routes": [
        {
            "id": "ezproxy",
            "kind": "proxy",
            "loginUrl": "https://login.ezproxy.example.edu/login",
            "rewrite": "https://{host_dash}.ezproxy.example.edu{path_query}",
            "proxyHost": "ezproxy.example.edu",
            "loggedIn": {"urlExcludes": ["/login"]},
            "form": {"hosts": ["login.ezproxy.example.edu"]},
        },
        {
            "id": "sso",
            "kind": "federated",
            "loginUrl": "https://sso.example.edu/login",
            "loggedIn": {"urlIncludes": ["library.example.edu"]},
        },
    ],
}


def builtin_scnu() -> profiles.Institution:
    with tempfile.TemporaryDirectory() as empty:
        institutions, errors = profiles.load_institutions(user=Path(empty))
    assert errors == {}
    return institutions["scnu"]


class BuiltinScnuTest(unittest.TestCase):
    def test_loads_both_routes(self) -> None:
        scnu = builtin_scnu()
        self.assertEqual(scnu.search_name, "South China Normal University")
        self.assertEqual([(route.id, route.kind) for route in scnu.routes], [("carsi", "federated"), ("vpn", "proxy")])

    def test_vpn_rewrite_matches_the_old_hard_coded_rule(self) -> None:
        vpn = builtin_scnu().route("vpn")
        for url in PUBLISHER_URLS:
            self.assertEqual(vpn.rewrite_url(url), legacy_vpn_url(url), url)

    def test_proxied_detection_matches_the_old_rule(self) -> None:
        vpn = builtin_scnu().route("vpn")
        urls = PUBLISHER_URLS + [legacy_vpn_url(url) for url in PUBLISHER_URLS] + ["https://libvpn.scnu.edu.cn/portal/#!/login"]
        for url in urls:
            self.assertEqual(vpn.is_proxied(url), legacy_is_vpn(url), url)

    def test_login_checks_match_the_old_rules(self) -> None:
        scnu = builtin_scnu()
        carsi_urls = [
            "https://ds.carsi.edu.cn/resource/resource.php",
            "https://ds.carsi.edu.cn/wxds/",
            "https://ds.carsi.edu.cn/Shibboleth.sso/Login?entityID=x",
            "https://ds.carsi.edu.cn/login",
            "https://sso.scnu.edu.cn/AccountService/user/login.html",
        ]
        for url in carsi_urls:
            self.assertEqual(scnu.route("carsi").logged_in.satisfied(url, "任意文字"), legacy_carsi_logged_in(url), url)
        vpn_pages = [
            ("https://libvpn.scnu.edu.cn/portal/#!/login", "用户名 密码 登录"),
            ("https://libvpn.scnu.edu.cn/portal/#!/service", "资源列表"),
            ("https://libvpn.scnu.edu.cn/portal/#!/service", "请输入密码"),
        ]
        for url, text in vpn_pages:
            self.assertEqual(scnu.route("vpn").logged_in.satisfied(url, text), legacy_vpn_logged_in(url, text), url)

    def test_federated_route_keeps_the_url(self) -> None:
        carsi = builtin_scnu().route("carsi")
        self.assertEqual(carsi.rewrite_url(PUBLISHER_URLS[0]), PUBLISHER_URLS[0])
        self.assertFalse(carsi.is_proxied(PUBLISHER_URLS[0]))

    def test_password_goes_only_to_listed_https_hosts(self) -> None:
        form = builtin_scnu().route("carsi").form
        self.assertTrue(form.allows("https://sso.scnu.edu.cn/AccountService/user/login.html"))
        for url in [
            "http://sso.scnu.edu.cn/AccountService/user/login.html",
            "https://sso.scnu.edu.cn.attacker.example/login",
            "https://ieeexplore.ieee.org/document/1",
            "https://libvpn.scnu.edu.cn/portal/#!/login",
        ]:
            self.assertFalse(form.allows(url), url)


class TemplateTest(unittest.TestCase):
    def test_ezproxy_host_and_prefix_styles(self) -> None:
        host_style = profiles.parse_institution(VALID, "test").route("ezproxy")
        self.assertEqual(
            host_style.rewrite_url("https://www.jstor.org/stable/123?seq=1"),
            "https://www-jstor-org.ezproxy.example.edu/stable/123?seq=1",
        )
        self.assertTrue(host_style.is_proxied("https://www-jstor-org.ezproxy.example.edu/stable/123"))
        prefix = copy.deepcopy(VALID)
        prefix["routes"][0]["rewrite"] = "https://login.ezproxy.example.edu/login?url={url}"
        route = profiles.parse_institution(prefix, "test").route("ezproxy")
        self.assertEqual(
            route.rewrite_url("https://www.jstor.org/stable/123"),
            "https://login.ezproxy.example.edu/login?url=https://www.jstor.org/stable/123",
        )


class ValidationTest(unittest.TestCase):
    def assert_rejected(self, mutate, fragment: str) -> None:
        data = copy.deepcopy(VALID)
        mutate(data)
        with self.assertRaises(profiles.ProfileError) as caught:
            profiles.parse_institution(data, "p.json")
        self.assertIn(fragment, str(caught.exception))

    def test_errors_name_the_field(self) -> None:
        cases = [
            (lambda d: d.pop("routes"), "p.json: routes"),
            (lambda d: d.__setitem__("id", "Bad Id"), "p.json.id"),
            (lambda d: d.__setitem__("home", "http://library.example.edu/"), "p.json.home"),
            (lambda d: d["routes"][0].__setitem__("kind", "vpn"), "routes[0].kind"),
            (lambda d: d["routes"][0].pop("rewrite"), "routes[0].rewrite"),
            (lambda d: d["routes"][0].__setitem__("rewrite", "https://{hostname}.x.edu"), "unknown placeholders"),
            (lambda d: d["routes"][0].__setitem__("rewrite", "https://proxy.x.edu{path_query}"), "publisher host or URL"),
            (lambda d: d["routes"][0].pop("proxyHost"), "routes[0].proxyHost"),
            (lambda d: d["routes"][1].__setitem__("rewrite", "https://{host}.x.edu"), "proxy routes only"),
            (lambda d: d["routes"][1].__setitem__("loginUrl", "http://sso.example.edu/login"), "routes[1].loginUrl"),
            (lambda d: d["routes"][1].__setitem__("loggedIn", {}), "routes[1].loggedIn"),
            (lambda d: d["routes"][0].__setitem__("form", {"hosts": []}), "routes[0].form.hosts"),
            (lambda d: d["routes"][0]["form"].__setitem__("password", ""), "routes[0].form.password"),
            (lambda d: d["routes"][1].__setitem__("id", "ezproxy"), "route ids must be unique"),
        ]
        for mutate, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assert_rejected(mutate, fragment)


class LoadingTest(unittest.TestCase):
    def test_user_profiles_replace_builtins_and_report_broken_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            user = Path(folder)
            override = json.loads((profiles.BUILTIN_DIR / "scnu.json").read_text(encoding="utf-8"))
            override["name"] = "华师（本地修改）"
            (user / "scnu.json").write_text(json.dumps(override, ensure_ascii=False), encoding="utf-8")
            (user / "example-u.json").write_text(json.dumps(VALID), encoding="utf-8")
            (user / "broken.json").write_text("{not json", encoding="utf-8")
            institutions, errors = profiles.load_institutions(user=user)
        self.assertEqual(institutions["scnu"].name, "华师（本地修改）")
        self.assertIn("example-u", institutions)
        self.assertEqual([Path(path).name for path in errors], ["broken.json"])

    def test_choose_institution(self) -> None:
        scnu = builtin_scnu()
        other = profiles.parse_institution(VALID, "test")
        both = {"scnu": scnu, "example-u": other}
        self.assertIs(profiles.choose_institution(both, {}, "example-u", "scnu"), other)
        self.assertIs(profiles.choose_institution(both, {}, None, "scnu"), scnu)
        self.assertIs(profiles.choose_institution({"scnu": scnu}, {}, None, None), scnu)
        with self.assertRaisesRegex(profiles.ProfileError, "several institutions"):
            profiles.choose_institution(both, {}, None, None)
        with self.assertRaisesRegex(profiles.ProfileError, "known: example-u, scnu"):
            profiles.choose_institution(both, {}, "nowhere", None)
        with self.assertRaisesRegex(profiles.ProfileError, "its profile is invalid"):
            profiles.choose_institution(both, {"/x/nowhere.json": "bad"}, "nowhere", None)

    def test_unknown_route_lists_the_routes(self) -> None:
        with self.assertRaisesRegex(profiles.ProfileError, "its routes: carsi, vpn"):
            builtin_scnu().route("ezproxy")


if __name__ == "__main__":
    unittest.main()
