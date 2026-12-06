"""dsh-library-access: one JSON request in, one JSON result out.

The plugin never opens or closes a browser per call. host.py keeps one visible
Chrome alive; this client attaches to it over CDP, so the human sees a single
window that stays put while being asked to log in or clear a challenge.

Everything institution-specific comes from a profile (see profiles.py): the
routes, where each one logs in, how a logged-in page looks, which hosts may
receive the stored account, and how a proxy rewrites publisher URLs.

Requests:
  {"op":"setup"}
  {"op":"open","url":...,"institution":...,"route":<route id>|"direct","front":true}
  {"op":"state"}
  {"op":"login","institution":...,"route":<route id>,"timeoutMinutes":6}
  {"op":"fetch","doi"|"url"|"title":...,"institution":...,"route":"auto"|<route id>,"outDir":...}
  {"op":"stop"}
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

import credentials
from profiles import Institution, ProfileError, Route, choose_institution, load_institutions, store_dir, user_dir

HERE = Path(__file__).resolve().parent
STORE = store_dir()
STOP = STORE / "browser.stop"
PORT = int((os.environ.get("LIBRARY_ACCESS_PORT") or "9333").strip())
CDP = f"http://127.0.0.1:{PORT}"
AUTOLOGIN_COOLDOWN_SECONDS = 15 * 60

CHALLENGE_RE = re.compile(
    r"Just a moment|Performing security verification|安全验证|验证您不是自动程序"
    r"|Are you a robot|confirm you are a human|captcha|Challenges?\.cloudflare",
    re.I,
)
PAYWALL_RE = re.compile(
    r"Get access|Buy article|Purchase|Institutional Sign In|Access through"
    r"|Log in to access|Subscribe|获取全文|登录后|机构登录",
    re.I,
)
ENTITLED_RE = re.compile(r"Access provided by|Accessed from|Full Text|全文", re.I)
# Elements that mean a human has to finish the login: image codes, sliders, embedded challenges.
CAPTCHA_SELECTOR = ", ".join(
    [
        "input[name*=captcha i]",
        "input[id*=captcha i]",
        "input[placeholder*=验证码]",
        "input[name*=vcode i]",
        "input[id*=vcode i]",
        "input[name*=checkcode i]",
        "input[id*=checkcode i]",
        "img[src*=captcha i]",
        "img[id*=captcha i]",
        "iframe[src*=captcha i]",
        ".geetest_holder",
        "#nc_1_wrapper",
    ]
)
# Tags the password field, the account field and the submit control of the visible login form.
MARK_LOGIN_FIELDS = """({password, username, submit}) => {
    const visible = el => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
    for (const el of document.querySelectorAll('[data-dsh-library-field]')) el.removeAttribute('data-dsh-library-field');
    const secret = [...document.querySelectorAll(password)].find(visible);
    if (!secret) return false;
    const scope = secret.form || document;
    let account = username ? [...document.querySelectorAll(username)].find(visible) : undefined;
    if (!account) {
        const texts = [...scope.querySelectorAll('input')].filter(el => visible(el)
            && ['', 'text', 'email', 'tel', 'number'].includes((el.getAttribute('type') || '').toLowerCase()));
        const before = texts.filter(el => el.compareDocumentPosition(secret) & Node.DOCUMENT_POSITION_FOLLOWING);
        account = before[before.length - 1];
    }
    if (!account) return false;
    let button = submit ? [...document.querySelectorAll(submit)].find(visible) : undefined;
    if (!button) {
        const label = /^\\s*(登\\s*录|登入|log\\s*in|sign\\s*in)\\s*$/i;
        button = [...scope.querySelectorAll('button, input[type=submit], input[type=button], a, [role=button]')]
            .find(el => visible(el) && (el.type === 'submit' || label.test(el.innerText || el.value || '')));
    }
    secret.setAttribute('data-dsh-library-field', 'password');
    account.setAttribute('data-dsh-library-field', 'username');
    if (button) button.setAttribute('data-dsh-library-field', 'submit');
    return true;
}"""
VISIBLE_MATCH = """(selector) => [...document.querySelectorAll(selector)]
    .some(el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length))"""


class Failure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------- #
# Institutions
# --------------------------------------------------------------------------- #


def institution_for(request: dict[str, Any]) -> Institution:
    institutions, errors = load_institutions()
    try:
        return choose_institution(
            institutions, errors, request.get("institution"), os.environ.get("LIBRARY_ACCESS_INSTITUTION")
        )
    except ProfileError as error:
        raise Failure("BAD_ARGS", str(error)) from error


def route_for(institution: Institution, route_id: str) -> Route:
    try:
        return institution.route(route_id)
    except ProfileError as error:
        raise Failure("BAD_ARGS", str(error)) from error


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #


def http_get(url: str, timeout: int = 45) -> tuple[int, str, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 dsh-library-access"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers.get("content-type", ""), response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("content-type", "") if error.headers else "", error.read()
    except Exception as error:  # noqa: BLE001 - network boundary
        raise Failure("NETWORK", f"cannot reach {url}: {error}") from error


def get_json(url: str) -> dict[str, Any]:
    status, _content_type, body = http_get(url)
    if status >= 400 or not body:
        return {}
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return {}


def resolve_doi(doi: str) -> str:
    cleaned = doi.strip()
    cleaned = re.sub(r"^https?://(dx\.)?doi\.org/", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^doi:\s*", "", cleaned, flags=re.I)
    return cleaned


def crossref(doi: str) -> dict[str, Any]:
    data = get_json(f"https://api.crossref.org/works/{urllib.parse.quote(doi)}")
    item = (data.get("message") or {}) if data else {}
    if not item:
        return {}
    authors = [
        f"{entry.get('given', '')} {entry.get('family', '')}".strip()
        for entry in item.get("author") or []
        if isinstance(entry, dict)
    ]
    year = None
    for key in ("published-print", "published-online", "issued", "created"):
        parts = ((item.get(key) or {}).get("date-parts") or [[None]])[0]
        if parts and isinstance(parts[0], int):
            year = parts[0]
            break
    return {
        "title": re.sub(r"\s+", " ", (item.get("title") or [""])[0] or "").strip(),
        "authors": authors,
        "year": year,
        "venue": ((item.get("container-title") or [""])[0] or "").strip(),
        "doi": item.get("DOI") or doi,
        "url": item.get("URL") or f"https://doi.org/{doi}",
        "pdfUrl": ((item.get("link") or [{}])[0] or {}).get("URL") or "",
    }


def openalex(doi: str) -> dict[str, Any]:
    data = get_json(f"https://api.openalex.org/works/https://doi.org/{urllib.parse.quote(doi)}")
    if not data:
        return {}
    best = (data.get("best_oa_location") or {})
    return {
        "title": data.get("title") or "",
        "year": data.get("publication_year"),
        "pdfUrl": best.get("pdf_url") or "",
        "oa": bool(data.get("open_access", {}).get("is_oa")),
    }


def crossref_title(title: str) -> dict[str, Any]:
    query = urllib.parse.urlencode({"query.bibliographic": title, "rows": 3})
    data = get_json(f"https://api.crossref.org/works?{query}")
    items = (data.get("message") or {}).get("items") or []
    for item in items:
        doi = item.get("DOI") or ""
        if doi:
            return crossref(doi)
    return {}


def arxiv_pdf(doi: str) -> str:
    match = re.search(r"arxiv[.:/](\d{4}\.\d{4,5})", doi, re.I)
    return f"https://arxiv.org/pdf/{match.group(1)}" if match else ""


def merge(*papers: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for paper in papers:
        for key, value in (paper or {}).items():
            if value not in (None, "", [], {}) and merged.get(key) in (None, "", [], {}):
                merged[key] = value
    return merged


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #


def slug(text: str, limit: int = 60) -> str:
    cleaned = re.sub(r"[^\w一-鿿]+", "-", text or "", flags=re.U)
    return cleaned.strip("-")[:limit].strip("-") or "paper"


def build_filename(paper: dict[str, Any]) -> str:
    author = (paper.get("authors") or ["paper"])[0].split()[-1] if paper.get("authors") else "paper"
    year = paper.get("year") or ""
    doi = paper.get("doi") or ""
    tail = hashlib.sha1(doi.encode("utf-8")).hexdigest()[:6] if doi else ""
    parts = [slug(author, 24), str(year), slug(paper.get("title") or "", 60)]
    name = "-".join(part for part in parts if part)
    return f"{name}-{tail}.pdf" if tail else f"{name}.pdf"


def is_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def pdf_pages(path: Path) -> int | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    count = len(re.findall(rb"/Type\s*/Page[^s]", raw))
    return count or None


def out_dir(value: str | None) -> Path:
    target = Path(value) if value else Path.cwd() / "references"
    target.mkdir(parents=True, exist_ok=True)
    return target


def save_pdf(data: bytes, folder: Path, paper: dict[str, Any]) -> dict[str, Any]:
    path = folder / build_filename(paper)
    if path.exists():
        path = folder / f"{path.stem}-{hashlib.sha1(data).hexdigest()[:6]}.pdf"
    path.write_bytes(data)
    return {
        "path": str(path),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "pages": pdf_pages(path),
        "format": "pdf",
    }


# --------------------------------------------------------------------------- #
# Host lifecycle
# --------------------------------------------------------------------------- #


def cdp_alive() -> bool:
    try:
        with urllib.request.urlopen(f"{CDP}/json/version", timeout=2) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001 - absence is the normal cold case
        return False


def ensure_host(start_url: str = "") -> None:
    if cdp_alive():
        return
    STORE.mkdir(parents=True, exist_ok=True)
    log = open(STORE / "host.log", "ab")
    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(  # noqa: S603 - fixed argv, own script
        [sys.executable, str(HERE / "host.py"), "--port", str(PORT), "--url", start_url],
        cwd=str(HERE),
        stdout=log,
        stderr=log,
        stdin=subprocess.DEVNULL,
        creationflags=flags if os.name == "nt" else 0,
        close_fds=True,
    )
    deadline = time.time() + 90
    while time.time() < deadline:
        if cdp_alive():
            return
        time.sleep(0.5)
    raise Failure("BROWSER", f"the browser host did not start; see {STORE / 'host.log'}")


def attach(pw):
    browser = pw.chromium.connect_over_cdp(CDP)
    context = browser.contexts[0]
    pages = [page for page in context.pages if page.url not in ("about:blank", "")]
    page = pages[-1] if pages else (context.pages[0] if context.pages else context.new_page())
    return browser, context, page


def front(page) -> None:
    try:
        session = page.context.new_cdp_session(page)
        window = session.send("Browser.getWindowForTarget")
        session.send(
            "Browser.setWindowBounds",
            {"windowId": window["windowId"], "bounds": {"windowState": "normal"}},
        )
    except Exception:  # noqa: BLE001 - focus is cosmetic
        pass


# --------------------------------------------------------------------------- #
# Page helpers
# --------------------------------------------------------------------------- #


def read_state(page) -> dict[str, str]:
    try:
        return page.evaluate(
            """(() => ({url: location.href, title: document.title,
              text: (document.body && document.body.innerText || '').slice(0, 6000)}))()"""
        )
    except PlaywrightError:
        return {"url": "", "title": "", "text": ""}


def go(page, url: str, wait: int = 4_000) -> dict[str, str]:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    except PlaywrightError as error:
        raise Failure("TIMEOUT", f"page did not load: {url} ({error})") from error
    page.wait_for_timeout(wait)
    return read_state(page)


def same_host(a: str, b: str) -> bool:
    return urllib.parse.urlsplit(a).netloc == urllib.parse.urlsplit(b).netloc


def visible_match(page, selector: str) -> bool:
    try:
        return bool(page.evaluate(VISIBLE_MATCH, selector))
    except PlaywrightError:
        return False


def grab(page, url: str) -> bytes:
    """Download bytes, preferring the page's own fetch stack.

    A WebVPN gateway may serve a chain Playwright's request client refuses
    ("unable to verify the first certificate"), while Chrome itself accepts it,
    so a same-origin URL goes through the page.
    """
    if same_host(url, page.url):
        try:
            payload = page.evaluate(
                """async (u) => {
                    const r = await fetch(u, {credentials: 'include'});
                    const buf = await r.arrayBuffer();
                    const bytes = new Uint8Array(buf);
                    let s = '';
                    for (let i = 0; i < bytes.length; i += 0x8000) {
                        s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
                    }
                    return {status: r.status, b64: btoa(s)};
                }""",
                url,
            )
            data = base64.b64decode(payload["b64"])
            if payload["status"] < 400 and is_pdf(data):
                return data
        except PlaywrightError:
            pass
    try:
        response = page.context.request.get(url, timeout=120_000)
        data = response.body()
        if response.status < 400 and is_pdf(data):
            return data
    except PlaywrightError:
        pass
    raise Failure("DOWNLOAD", f"no PDF bytes from {url}")


def publisher_url(url: str) -> str:
    """Follow doi.org to the publisher host once.

    A host-rewriting proxy proxies per origin: `doi-org-s.<gateway>` forwards
    to the publisher but keeps the doi.org host in the address bar, so the
    publisher rules never match. Resolving the DOI first keeps the proxy host honest.
    """
    if "doi.org" not in urllib.parse.urlsplit(url).netloc:
        return url
    opener = urllib.request.build_opener()
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with opener.open(request, timeout=30) as response:
            resolved = response.geturl()
            return resolved or url
    except Exception:  # noqa: BLE001 - the direct route still works
        return url


def contains(pattern: re.Pattern[str], *texts: str) -> bool:
    return any(pattern.search(text or "") for text in texts)


# --------------------------------------------------------------------------- #
# Login: route state, stored-account auto-login, human handoff
# --------------------------------------------------------------------------- #


def route_logged_in(page, route: Route) -> bool:
    """Load the route's login URL: an authenticated session lands past the form."""
    state = go(page, route.login_url)
    return route.logged_in.satisfied(state.get("url", ""), state.get("text", ""))


def on_login_host(route: Route, url: str) -> bool:
    return route.form is not None and urllib.parse.urlsplit(url).hostname in route.form.hosts


def wait_for_auth(page, route: Route, seconds: int) -> bool:
    """Watch the current page, without reloading it, until the route is authenticated."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = read_state(page)
        if route.logged_in.satisfied(state.get("url", ""), state.get("text", "")):
            return True
        page.wait_for_timeout(3_000)
    return route_logged_in(page, route)


def autofill(page, institution: Institution, route: Route) -> str:
    """Type the stored account into the route's login page once.

    Returns one of:
      submitted         the form was sent and the page left it
      rejected          the form came back: the stored password was refused
      needs-human       a captcha, slider or second factor waits for the human
      no-credentials    nothing stored for this institution/route
      cooldown          a recent attempt was rejected; no automatic retry yet
      not-a-login-page  no allowed login form on the current page
    """
    if route.form is None:
        return "not-a-login-page"
    if not credentials.supported():
        return "no-credentials"
    if autologin_paused(institution, route):
        return "cooldown"
    account = credentials.lookup(institution.id, route.id)
    if account is None:
        return "no-credentials"
    password_selector = route.form.password or "input[type=password]"
    try:
        page.wait_for_selector(password_selector, state="visible", timeout=15_000)
    except PlaywrightError:
        return "not-a-login-page"
    if not route.form.allows(page.url):
        return "not-a-login-page"
    marked = page.evaluate(
        MARK_LOGIN_FIELDS,
        {"password": password_selector, "username": route.form.username, "submit": route.form.submit},
    )
    if not marked:
        return "not-a-login-page"
    try:
        page.fill("[data-dsh-library-field=username]", account.username)
        page.fill("[data-dsh-library-field=password]", account.password)
    except PlaywrightError:
        # Never echo Playwright's message here: this call carried the password.
        raise Failure(
            "LOGIN", f"could not fill the {route.id} login form; set form.username/form.password in the profile"
        ) from None
    if visible_match(page, CAPTCHA_SELECTOR):
        front(page)
        return "needs-human"
    if visible_match(page, "[data-dsh-library-field=submit]"):
        page.click("[data-dsh-library-field=submit]", timeout=10_000)
    else:
        page.press("[data-dsh-library-field=password]", "Enter")
    deadline = time.time() + 20
    while time.time() < deadline:
        page.wait_for_timeout(1_000)
        state = read_state(page)
        if route.logged_in.satisfied(state.get("url", ""), state.get("text", "")) or not on_login_host(
            route, state.get("url", "")
        ):
            credentials.cooldown_marker(institution.id, route.id).unlink(missing_ok=True)
            return "submitted"
    if visible_match(page, password_selector):
        marker = credentials.cooldown_marker(institution.id, route.id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(time.time()), encoding="utf-8")
        front(page)
        return "rejected"
    front(page)
    return "needs-human"


def autologin_paused(institution: Institution, route: Route) -> bool:
    """A rejected password pauses auto-login so a wrong password cannot lock the account."""
    marker = credentials.cooldown_marker(institution.id, route.id)
    return marker.exists() and time.time() - marker.stat().st_mtime < AUTOLOGIN_COOLDOWN_SECONDS


def login_block(outcome: str, institution: Institution, route: Route) -> dict[str, Any]:
    """The status a fetch reports when the route could not be authenticated."""
    where = f"{institution.id}/{route.id}"
    if outcome == "no-credentials":
        return {
            "status": "needs-login",
            "message": f"没有保存 {where} 的账号：请用户在终端运行 library_setup 给出的命令录入，"
            f"或调用 library_login 让用户在窗口里登录",
        }
    if outcome in ("rejected", "cooldown"):
        return {
            "status": "login-failed",
            "message": f"保存的 {where} 账号被登录页拒绝，15 分钟内不再自动尝试：请用户在终端重新录入，"
            f"或调用 library_login 让用户在窗口里登录",
        }
    if outcome == "needs-human":
        return {"status": "needs-human", "message": f"{where} 登录需要验证码或二次验证：窗口已置前，请用户完成后重试"}
    return {"status": "needs-login", "message": f"{where} 未登录，且没有找到可自动填写的登录表单：调用 library_login"}


def ensure_logged_in(page, institution: Institution, route: Route) -> dict[str, Any] | None:
    """None once the route is authenticated, else the status to report."""
    if route_logged_in(page, route):
        return None
    outcome = autofill(page, institution, route)
    if outcome == "submitted" and wait_for_auth(page, route, 30):
        return None
    return login_block(outcome, institution, route)


# --------------------------------------------------------------------------- #
# Fetching through a route
# --------------------------------------------------------------------------- #


def federate(page, article_url: str, search_name: str) -> dict[str, Any]:
    """Institutional login on the publishers this plugin knows deeply."""
    host = urllib.parse.urlsplit(article_url).netloc
    if host == "ieeexplore.ieee.org":
        try:
            page.locator("a.inst-sign-in").first.click(timeout=10_000)
            page.wait_for_timeout(2_000)
            page.get_by_text("Access Through Your Institution", exact=False).first.click(
                timeout=20_000
            )
            page.wait_for_timeout(12_000)  # the SeamlessAccess widget renders late
            field = page.locator('input[aria-label="Search for your Institution"]')
            field.click(timeout=20_000)
            field.type(search_name, delay=60)
            page.wait_for_timeout(3_000)
            page.get_by_text(search_name, exact=True).first.click(timeout=15_000)
            page.wait_for_timeout(8_000)
            return {"ok": True, "method": "ieee-seamlessaccess"}
        except PlaywrightError as error:
            return {"ok": False, "method": "ieee-seamlessaccess", "error": str(error)[:200]}
    if host == "link.springer.com":
        wayf = "https://wayf.springernature.com?redirect_uri=" + urllib.parse.quote(
            article_url, safe=""
        )
        go(page, wayf)
        try:
            field = page.locator("#autocomplete-input").first
            field.click(timeout=10_000)
            field.type(search_name, delay=60)
            page.wait_for_timeout(2_500)
            page.locator('[role="option"]').first.click(timeout=10_000)
            page.wait_for_timeout(2_000)
            page.locator("#institution-submit").first.click(timeout=8_000)
            page.wait_for_timeout(6_000)
            return {"ok": True, "method": "springer-wayf"}
        except PlaywrightError as error:
            return {"ok": False, "method": "springer-wayf", "error": str(error)[:200]}
    return {"ok": False, "method": "none"}


def pdf_candidates(page, article_url: str, paper: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    final_url = page.url or article_url
    try:
        meta = page.evaluate(
            """(() => {
                const c = (n) => document.querySelector(`meta[name="${n}"]`)?.content || '';
                return {
                    pdf: c('citation_pdf_url'),
                    anchors: [...document.querySelectorAll('a')]
                        .map(a => a.href || '')
                        .filter(h => /stampPDF|getPDF|\\.pdf(\\?|$)|\\/pdf\\//i.test(h))
                        .slice(0, 10)
                };
            })()"""
        )
    except PlaywrightError:
        meta = {}
    if meta.get("pdf"):
        urls.append(meta["pdf"])
    urls.extend(meta.get("anchors") or [])
    known = paper.get("pdfUrl")
    if known:
        urls.append(known)
    match = re.search(
        r"(?:ieeexplore\.ieee\.org|ieeexplore-ieee-org[^/]*)/document/(\d+)", final_url
    )
    if match:
        urls.append(f"https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber={match.group(1)}")
    return list(dict.fromkeys(urls))


def fetch_via_route(
    page, institution: Institution, route: Route, article_url: str, paper: dict[str, Any]
) -> dict[str, Any]:
    target = route.rewrite_url(publisher_url(article_url))
    blocked = ensure_logged_in(page, institution, route)
    if blocked is not None:
        return blocked

    state = go(page, target, wait=6_000)
    text, title = state.get("text", ""), state.get("title", "")

    if on_login_host(route, state.get("url", "")):
        return {"status": "needs-login", "message": f"{institution.id}/{route.id} 要求重新登录：调用 library_login"}

    if contains(CHALLENGE_RE, text, title):
        front(page)
        page.wait_for_timeout(90_000)
        state = go(page, target, wait=5_000)
        text, title = state.get("text", ""), state.get("title", "")
        if contains(CHALLENGE_RE, text, title):
            return {
                "status": "needs-human",
                "message": "出版社人机验证仍未通过；窗口已置前，请完成验证后重试",
                "url": state.get("url", ""),
            }

    if route.kind == "federated" and not contains(ENTITLED_RE, text) and contains(PAYWALL_RE, text):
        federation = federate(page, article_url, institution.search_name)
        state = go(page, target, wait=6_000)
        text = state.get("text", "")
        if not contains(ENTITLED_RE, text):
            return {
                "status": "paywalled",
                "message": f"机构登录未拿到权限（{federation.get('method')}）",
                "url": state.get("url", ""),
            }

    candidates = pdf_candidates(page, target, paper)
    if route.kind == "proxy":
        candidates = [url if route.is_proxied(url) else route.rewrite_url(url) for url in candidates]

    for candidate in candidates:
        try:
            data = grab(page, candidate)
        except Failure:
            continue
        return {"status": "downloaded", "bytes": data, "pdfUrl": candidate}

    return {
        "status": "paywalled",
        "message": "页面没有给出 PDF 入口",
        "url": state.get("url", ""),
    }


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #


def action_setup() -> dict[str, Any]:
    """What is configured, without opening a browser and without any password."""
    institutions, errors = load_institutions()
    accounts = credentials.list_accounts() if credentials.supported() else []
    command = f'& "{sys.executable}" "{HERE / "credentials.py"}" set <institution> [--route <route>]'
    listing = []
    for institution in sorted(institutions.values(), key=lambda entry: entry.id):
        paused = [route.id for route in institution.routes if autologin_paused(institution, route)]
        listing.append(
            {
                "id": institution.id,
                "name": institution.name,
                "profile": institution.source,
                "routes": [
                    {"id": route.id, "kind": route.kind, "autoLogin": route.form is not None}
                    for route in institution.routes
                ],
                "accounts": [
                    {"route": account.route, "username": account.username}
                    for account in accounts
                    if account.institution == institution.id
                ],
                "autoLoginPaused": paused,
            }
        )
    return {
        "ok": True,
        "institutions": listing,
        "invalidProfiles": errors,
        "defaultInstitution": os.environ.get("LIBRARY_ACCESS_INSTITUTION") or None,
        "profileDir": str(user_dir()),
        "credentialStore": "Windows Credential Manager" if credentials.supported() else "unavailable (Windows only)",
        "credentialCommand": command,
        "note": "账号密码只能由用户自己在终端里录入（PowerShell 中运行 credentialCommand）；不要在对话里索要或转述密码。",
    }


def action_open(request: dict[str, Any]) -> dict[str, Any]:
    url = request.get("url") or ""
    if not url:
        raise Failure("BAD_ARGS", "url is required")
    route_id = request.get("route") or "direct"
    target, start = url, ""
    if route_id != "direct":
        institution = institution_for(request)
        target, start = route_for(institution, route_id).rewrite_url(url), institution.home
    ensure_host(start)
    with sync_playwright() as pw:
        _browser, _context, page = attach(pw)
        if request.get("front", True):
            front(page)
        state = go(page, target, wait=request.get("wait", 5_000))
        text, title = state.get("text", ""), state.get("title", "")
        return {
            "ok": True,
            "url": state.get("url", target),
            "title": title,
            "route": route_id,
            "challenge": contains(CHALLENGE_RE, text, title),
            "paywall": contains(PAYWALL_RE, text) and not contains(ENTITLED_RE, text),
            "entitled": contains(ENTITLED_RE, text),
            "snippet": re.sub(r"\s+", " ", text)[:500],
        }


def action_state() -> dict[str, Any]:
    ensure_host()
    with sync_playwright() as pw:
        _browser, _context, page = attach(pw)
        state = read_state(page)
        text, title = state.get("text", ""), state.get("title", "")
        return {
            "ok": True,
            "url": state.get("url", ""),
            "title": title,
            "challenge": contains(CHALLENGE_RE, text, title),
            "paywall": contains(PAYWALL_RE, text) and not contains(ENTITLED_RE, text),
            "host": CDP,
        }


def action_login(request: dict[str, Any]) -> dict[str, Any]:
    institution = institution_for(request)
    route = route_for(institution, request.get("route") or institution.routes[0].id)
    minutes = int(request.get("timeoutMinutes") or 6)
    ensure_host(institution.home)
    with sync_playwright() as pw:
        _browser, _context, page = attach(pw)
        front(page)
        if route_logged_in(page, route):
            return login_result(institution, route, True, "already", page)
        outcome = autofill(page, institution, route)
        if outcome == "rejected":
            return {**login_result(institution, route, False, outcome, page), **login_block(outcome, institution, route)}
        logged_in = wait_for_auth(page, route, minutes * 60)
        return login_result(institution, route, logged_in, outcome, page)


def login_result(institution: Institution, route: Route, logged_in: bool, autofill_outcome: str, page) -> dict[str, Any]:
    if logged_in:
        hint = "已认证，可以继续取全文"
    elif autofill_outcome == "no-credentials":
        hint = "超时未认证：窗口仍开着。没有保存账号，可让用户按 library_setup 的命令在终端录入，之后自动登录"
    else:
        hint = "超时未认证：窗口仍开着，用户完成登录后再调用一次 login 或直接 fetch"
    return {
        "ok": True,
        "institution": institution.id,
        "route": route.id,
        "loggedIn": logged_in,
        "autofill": autofill_outcome,
        "url": read_state(page).get("url", ""),
        "hint": hint,
    }


def action_fetch(request: dict[str, Any]) -> dict[str, Any]:
    doi = resolve_doi(request.get("doi") or "")
    url = (request.get("url") or "").strip()
    title = (request.get("title") or "").strip()
    if not any((doi, url, title)):
        raise Failure("BAD_ARGS", "give at least one of doi, url or title")

    paper: dict[str, Any] = {}
    if doi:
        paper = merge(crossref(doi), openalex(doi))
        paper.setdefault("doi", doi)
    elif title:
        paper = crossref_title(title)
        doi = paper.get("doi") or ""
    if url:
        paper = merge(paper, {"url": url})
    if not paper.get("url") and doi:
        paper["url"] = f"https://doi.org/{doi}"

    article_url = paper.get("url") or url
    if not article_url:
        raise Failure("BAD_ARGS", "could not resolve an article URL")

    folder = out_dir(request.get("outDir"))
    if paper.get("title"):
        existing = folder / build_filename(paper)
        if existing.exists() and is_pdf(existing.read_bytes()):
            return {
                "ok": True,
                "status": "downloaded",
                "paper": paper,
                "file": {
                    "path": str(existing),
                    "bytes": existing.stat().st_size,
                    "pages": pdf_pages(existing),
                    "format": "pdf",
                    "deduplicated": True,
                },
                "route": "cache",
            }

    # Open access first: never buy a login for something free.
    for candidate in [arxiv_pdf(doi), paper.get("pdfUrl") or ""]:
        if not candidate:
            continue
        try:
            status, _content_type, body = http_get(candidate)
        except Failure:
            continue
        if status < 400 and is_pdf(body):
            return {
                "ok": True,
                "status": "downloaded",
                "paper": paper,
                "file": save_pdf(body, folder, paper),
                "route": "open-access",
                "pdfUrl": candidate,
            }

    institution = institution_for(request)
    route_id = request.get("route") or "auto"
    routes = list(institution.routes) if route_id == "auto" else [route_for(institution, route_id)]
    ensure_host(institution.home)
    with sync_playwright() as pw:
        _browser, _context, page = attach(pw)
        attempts: list[dict[str, Any]] = []
        for route in routes:
            result = fetch_via_route(page, institution, route, article_url, paper)
            if result.get("status") == "downloaded":
                return {
                    "ok": True,
                    "status": "downloaded",
                    "paper": paper,
                    "file": save_pdf(result["bytes"], folder, paper),
                    "institution": institution.id,
                    "route": route.id,
                    "pdfUrl": result.get("pdfUrl"),
                }
            attempts.append({"route": route.id, **{k: v for k, v in result.items() if k != "bytes"}})
        return {
            "ok": True,
            "status": attempts[-1]["status"],
            "institution": institution.id,
            "paper": paper,
            "attempts": attempts,
        }


def action_stop() -> dict[str, Any]:
    STOP.parent.mkdir(parents=True, exist_ok=True)
    STOP.write_text("stop", encoding="utf-8")
    deadline = time.time() + 15
    while time.time() < deadline and cdp_alive():
        time.sleep(0.5)
    return {"ok": True, "stopped": not cdp_alive()}


def dispatch(request: dict[str, Any]) -> dict[str, Any]:
    op = request.get("op") or ""
    if op == "setup":
        return action_setup()
    if op == "open":
        return action_open(request)
    if op == "state":
        return action_state()
    if op == "login":
        return action_login(request)
    if op == "fetch":
        return action_fetch(request)
    if op == "stop":
        return action_stop()
    raise Failure("BAD_ARGS", f"unknown op: {op!r}")


def main() -> int:
    try:
        request = json.loads(sys.stdin.read() or "{}")
        result = dispatch(request)
    except Failure as error:
        print(json.dumps({"ok": False, "error": {"code": error.code, "message": error.message}}, ensure_ascii=False))
        return 0
    except PlaywrightError as error:
        print(json.dumps({"ok": False, "error": {"code": "BROWSER", "message": str(error)[:400]}}, ensure_ascii=False))
        return 0
    except Exception as error:  # noqa: BLE001 - last boundary before the model
        print(json.dumps({"ok": False, "error": {"code": "INTERNAL", "message": repr(error)[:400]}}, ensure_ascii=False))
        return 0
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
