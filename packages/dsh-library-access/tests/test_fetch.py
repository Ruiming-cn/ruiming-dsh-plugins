"""`fetch`: title matching, direct PDF links, route fallback, and login statuses.

Network and browser are replaced at the agent's own seams (search_json, get_json,
http_get, ensure_host, attach, route_logged_in), so these tests are deterministic and
need neither the SCNU network nor Playwright.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import agent, credentials

PDF = b"%PDF-1.7\n1 0 obj << /Type /Page >> endobj\ntrailer\n%%EOF\n"
HTML = b"<!doctype html><title>Article</title>"
ARXIV_PDF = "https://arxiv.org/pdf/1706.03762"

# Trimmed from the live answers on 2026-12-06 for "Attention Is All You Need".
CROSSREF_ATTENTION = {
    "message": {
        "items": [
            {"title": ["Attention Is All You Need"], "DOI": "10.65215/ysbyhc05", "author": [{"family": "Reprint"}], "is-referenced-by-count": 28},
            {"title": ["Is Attention All You Need?"], "DOI": "10.1007/978-3-031-84300-6_13", "author": [{"family": "Other"}], "is-referenced-by-count": 57},
            {"title": ["Attention Is All You Need"], "DOI": "10.1201/9781003561460-19", "author": [{"family": "Chapter"}], "is-referenced-by-count": 8},
        ]
    }
}
OPENALEX_ATTENTION = {
    "results": [
        {
            "title": "Attention Is All You Need",
            "doi": "https://doi.org/10.48550/arxiv.1706.03762",
            "cited_by_count": 130189,
            "publication_year": 2017,
            "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
        },
        {
            "title": "Attention Is All You Need In Speech Separation",
            "doi": "https://doi.org/10.1109/icassp39728.2021.9413901",
            "cited_by_count": 1056,
            "publication_year": 2021,
            "authorships": [{"author": {"display_name": "Cem Subakan"}}],
        },
    ]
}
# Several unrelated works are titled just "Attention".
CROSSREF_ATTENTION_SHORT = {
    "message": {
        "items": [
            {"title": ["Attention"], "DOI": "10.1007/978-1-4419-1428-6_1", "author": [{"family": "Styles"}], "is-referenced-by-count": 40},
            {"title": ["Attention"], "DOI": "10.1016/b978-0-12-375000-6.00038-7", "author": [{"family": "Posner"}], "is-referenced-by-count": 35},
            {"title": ["Attention and Effort"], "DOI": "10.2307/1421603", "author": [{"family": "Kahneman"}], "is-referenced-by-count": 9000},
        ]
    }
}


def answers(crossref_search, openalex_search):
    """A search_json stand-in. A dict is that source's answer; a string is why the source is unavailable."""

    def search_json(url: str) -> tuple[dict, str]:
        answer = crossref_search if url.startswith("https://api.crossref.org/works?") else openalex_search
        return (answer, "") if isinstance(answer, dict) else ({}, answer)

    return search_json


def searching(crossref_search, openalex_search):
    """Patch the title search with canned answers; DOI metadata lookups find nothing."""
    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.object(agent, "search_json", answers(crossref_search, openalex_search)))
    stack.enter_context(mock.patch.object(agent, "get_json", lambda url: {}))
    return stack


def never(name: str):
    def fail(*_args, **_kwargs):
        raise AssertionError(f"{name} must not be called")

    return fail


class FetchTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.home = tempfile.TemporaryDirectory()
        self.out = Path(self.home.name) / "references"
        patches = [
            mock.patch.dict(os.environ, {"DSH_HOME": self.home.name}),
            mock.patch.object(agent, "STOP", Path(self.home.name) / "browser.stop"),
        ]
        os.environ.pop("LIBRARY_ACCESS_INSTITUTION", None)
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.home.cleanup)

    def fetch(self, **request) -> dict:
        return agent.action_fetch({"outDir": str(self.out), **request})


class TitleSearchTest(FetchTestCase):
    def test_title_search_prefers_the_requested_paper(self) -> None:
        def http_get(url: str, timeout: int = 45):
            self.assertEqual(url, ARXIV_PDF)
            return 200, "application/pdf", PDF

        with searching(CROSSREF_ATTENTION, OPENALEX_ATTENTION), mock.patch.object(agent, "http_get", http_get), mock.patch.object(
            agent, "ensure_host", never("ensure_host")
        ):
            result = self.fetch(title="Attention Is All You Need")

        self.assertEqual(result["status"], "downloaded")
        self.assertEqual(result["route"], "open-access")
        self.assertEqual(result["paper"]["doi"].lower(), "10.48550/arxiv.1706.03762")
        self.assertNotEqual(result["paper"].get("title"), "Is Attention All You Need?")
        self.assertTrue(Path(result["file"]["path"]).exists())

    def test_title_search_reports_ambiguous_instead_of_wrong_paper(self) -> None:
        cases = [
            # Only near misses: the old code downloaded "Is Attention All You Need?" here.
            ("Attention Is All You Need", {"message": {"items": CROSSREF_ATTENTION["message"]["items"][1:2]}}, {"results": []}, "no-match"),
            # A one-word title is never a hit, even with a single exact match among the results.
            ("Attention", CROSSREF_ATTENTION_SHORT, {"results": []}, "too-short"),
            ("Attention", {"message": {"items": CROSSREF_ATTENTION_SHORT["message"]["items"][:1]}}, {"results": []}, "too-short"),
            # Unrelated works with the same full title and no clear citation lead.
            ("Attention Is All You Need", {"message": {"items": CROSSREF_ATTENTION["message"]["items"]}}, {"results": []}, "ambiguous"),
        ]
        for title, crossref_search, openalex_search, reason in cases:
            with self.subTest(title=title, reason=reason), searching(crossref_search, openalex_search), mock.patch.object(
                agent, "http_get", never("http_get")
            ), mock.patch.object(
                agent, "ensure_host", never("ensure_host")
            ):
                result = self.fetch(title=title)
            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "not-found")
            self.assertEqual(result["reason"], reason)
            self.assertTrue(result["candidates"], "candidates help the user refine the query")
            self.assertIn(result["candidates"][0]["title"], result["message"])

    def test_an_unavailable_source_is_reported_not_hidden(self) -> None:
        # OpenAlex out of quota leaves only Crossref's same-titled records: report it instead of guessing.
        with searching(CROSSREF_ATTENTION, "HTTP 429"), mock.patch.object(agent, "http_get", never("http_get")):
            result = self.fetch(title="Attention Is All You Need")
        self.assertEqual((result["status"], result["reason"]), ("not-found", "ambiguous"))
        self.assertEqual(result["unavailableSources"], {"openalex": "HTTP 429"})
        self.assertIn("openalex 检索不可用：HTTP 429", result["message"])

    def test_no_source_answering_is_a_network_failure(self) -> None:
        with searching("HTTP 503", "cannot reach api.openalex.org"), self.assertRaises(agent.Failure) as caught:
            self.fetch(title="Attention Is All You Need")
        self.assertEqual(caught.exception.code, "NETWORK")

    def test_title_similarity_rejects_reordered_and_extended_titles(self) -> None:
        wanted = agent.title_tokens("Attention Is All You Need")
        self.assertEqual(agent.title_score(wanted, agent.title_tokens("attention is all you need.")), 1.0)
        self.assertLess(agent.title_score(wanted, agent.title_tokens("Is Attention All You Need?")), agent.MIN_TITLE_SCORE)
        self.assertLess(
            agent.title_score(wanted, agent.title_tokens("Attention Is All You Need In Speech Separation")), agent.MIN_TITLE_SCORE
        )
        self.assertEqual(agent.title_tokens("<i>Deep</i> residual learning"), ["deep", "residual", "learning"])
        self.assertEqual(agent.title_tokens("基于注意力的模型"), list("基于注意力的模型"))


class DirectUrlTest(FetchTestCase):
    def test_direct_pdf_url_is_saved_without_login(self) -> None:
        url = "https://example.org/files/paper.pdf"
        with mock.patch.object(agent, "http_get", lambda candidate, timeout=45: (200, "application/pdf", PDF)), mock.patch.object(
            agent, "institution_for", never("institution_for")
        ), mock.patch.object(agent, "ensure_host", never("ensure_host")):
            result = self.fetch(url=url)
        self.assertEqual((result["status"], result["route"], result["pdfUrl"]), ("downloaded", "direct", url))
        self.assertEqual(Path(result["file"]["path"]).read_bytes(), PDF)

    def test_a_page_that_is_not_a_pdf_goes_on_to_the_routes(self) -> None:
        class Reached(Exception):
            pass

        def ensure_host(_start: str = "") -> None:
            raise Reached

        with mock.patch.object(agent, "http_get", lambda candidate, timeout=45: (200, "text/html", HTML)), mock.patch.object(
            agent, "ensure_host", ensure_host
        ), self.assertRaises(Reached):
            self.fetch(url="https://ieeexplore.ieee.org/document/9123456")

    def test_arxiv_abstract_link_resolves_to_its_pdf(self) -> None:
        self.assertEqual(agent.arxiv_id("https://arxiv.org/abs/1706.03762v7"), "1706.03762")
        self.assertEqual(agent.arxiv_id("https://arxiv.org/pdf/1706.03762"), "1706.03762")
        self.assertEqual(agent.arxiv_id("https://ieeexplore.ieee.org/document/1"), "")


class RouteFallbackTest(FetchTestCase):
    """The route loop: a broken route is recorded and the next one is tried."""

    def run_routes(self, vpn_result) -> dict:
        real_fetch_via_route = agent.fetch_via_route

        def fetch_via_route(page, institution, route, article_url, paper):
            if route.id == "carsi":
                return real_fetch_via_route(page, institution, route, article_url, paper)
            if isinstance(vpn_result, Exception):
                raise vpn_result
            return vpn_result

        def route_logged_in(_page, route):
            raise agent.Failure("TIMEOUT", f"page did not load: {route.login_url}")

        metadata = {"title": "A Paywalled Paper", "authors": ["Ada Lovelace"], "year": 2021, "doi": "10.1109/test.1"}
        with mock.patch.object(agent, "crossref", lambda doi: metadata), mock.patch.object(
            agent, "openalex", lambda doi: {}
        ), mock.patch.object(agent, "http_get", never("http_get")), mock.patch.object(
            agent, "publisher_url", lambda url: url
        ), mock.patch.object(agent, "ensure_host", lambda start="": None), mock.patch.object(
            agent, "sync_playwright", lambda: contextlib.nullcontext(None)
        ), mock.patch.object(agent, "attach", lambda pw: (None, None, object())), mock.patch.object(
            agent, "route_logged_in", route_logged_in
        ), mock.patch.object(agent, "fetch_via_route", fetch_via_route):
            return self.fetch(doi="10.1109/test.1", route="auto")

    def test_auto_route_continues_after_a_route_failure(self) -> None:
        result = self.run_routes({"status": "downloaded", "bytes": PDF, "pdfUrl": "https://x-s.libvpn.scnu.edu.cn:20080/a.pdf"})
        self.assertEqual((result["status"], result["route"]), ("downloaded", "vpn"))
        self.assertEqual([attempt["route"] for attempt in result["attempts"]], ["carsi"])
        self.assertEqual(result["attempts"][0]["status"], "failed")
        self.assertEqual(result["attempts"][0]["code"], "TIMEOUT")

    def test_every_route_failing_is_a_result_not_an_exception(self) -> None:
        result = self.run_routes(agent.Failure("TIMEOUT", "page did not load: vpn"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual([attempt["route"] for attempt in result["attempts"]], ["carsi", "vpn"])
        self.assertTrue(all(attempt["message"] for attempt in result["attempts"]))


class LoginStatusTest(FetchTestCase):
    def scnu(self):
        institutions, _errors = agent.load_institutions()
        return institutions["scnu"]

    def test_missing_account_beats_stale_cooldown(self) -> None:
        scnu = self.scnu()
        carsi = scnu.route("carsi")
        marker = credentials.cooldown_marker(scnu.id, carsi.id)
        marker.parent.mkdir(parents=True)
        marker.write_text("stale", encoding="utf-8")
        with mock.patch.object(credentials, "supported", lambda: True), mock.patch.object(
            credentials, "lookup", lambda institution, route: None
        ):
            outcome = agent.autofill(object(), scnu, carsi)
        self.assertEqual(outcome, "no-credentials")
        self.assertEqual(agent.login_block(outcome, scnu, carsi)["status"], "needs-login")

    def test_submitted_but_unauthenticated_message(self) -> None:
        scnu = self.scnu()
        with mock.patch.object(agent, "route_logged_in", lambda page, route: False), mock.patch.object(
            agent, "autofill", lambda page, institution, route: "submitted"
        ), mock.patch.object(agent, "wait_for_auth", lambda page, route, seconds: False), mock.patch.object(
            agent, "front", lambda page: None
        ):
            blocked = agent.ensure_logged_in(object(), scnu, scnu.route("carsi"))
        self.assertEqual(blocked["status"], "needs-human")
        self.assertIn("已提交", blocked["message"])
        self.assertNotIn("没有找到可自动填写的登录表单", blocked["message"])


class StopTest(FetchTestCase):
    def test_stop_file_is_removed_once_the_host_is_gone(self) -> None:
        with mock.patch.object(agent, "cdp_alive", lambda: False):
            result = agent.action_stop()
        self.assertEqual(result, {"ok": True, "stopped": True})
        self.assertFalse(agent.STOP.exists())


if __name__ == "__main__":
    unittest.main()
