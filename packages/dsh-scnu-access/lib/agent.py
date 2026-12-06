"""dsh-scnu-access: one JSON request in, one JSON result out.

The plugin never opens or closes a browser per call. host.py keeps one visible
Chrome alive; this client attaches to it over CDP, so the human sees a single
window that stays put while being asked to log in or clear a challenge.

Requests:
  {"op":"open","url":...,"route":"carsi"|"vpn"|"direct","front":true}
  {"op":"state"}
  {"op":"login","route":"carsi"|"vpn","timeoutMinutes":6}
  {"op":"fetch","doi"|"url"|"title":...,"route":"auto"|"carsi"|"vpn","outDir":...}
  {"op":"stop"}
"""

from __future__ import annotations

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

HERE = Path(__file__).resolve().parent
DSH_HOME = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
STORE = DSH_HOME / "storages" / "dsh-scnu-access"
STATE = STORE / "state.json"
STOP = STORE / "browser.stop"
PORT = int((os.environ.get("SCNU_ACCESS_PORT") or "9333").strip())
CDP = f"http://127.0.0.1:{PORT}"

ENTRANCE = "https://lib.scnu.edu.cn/resource/entrance/"
CARSI = (
    "https://ds.carsi.edu.cn/Shibboleth.sso/Login"
    "?entityID=https://idp.scnu.edu.cn/idp/shibboleth"
    "&target=https%3A%2F%2Fds.carsi.edu.cn%2Fwxds"
)
VPN_PORTAL = "https://libvpn.scnu.edu.cn/portal/#!/login"
VPN_SUFFIX = "-s.libvpn.scnu.edu.cn:20080"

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


class Failure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #


def http_get(url: str, timeout: int = 45) -> tuple[int, str, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 dsh-scnu-access"})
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
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text or "", flags=re.U)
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


def ensure_host(start_url: str = "https://lib.scnu.edu.cn/") -> None:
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


def grab(page, url: str) -> bytes:
    """Download bytes, preferring the page's own fetch stack.

    The WebVPN gateway serves a chain Playwright's request client refuses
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
            import base64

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


def vpn_url(url: str) -> str:
    """Rewrite a publisher URL onto the SCNU WebVPN gateway."""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc.replace(".", "-") + VPN_SUFFIX
    return urllib.parse.urlunsplit((parts.scheme or "https", host, parts.path or "/", parts.query, ""))


def publisher_url(url: str) -> str:
    """Follow doi.org to the publisher host once.

    The WebVPN gateway proxies per origin: `doi-org-s.libvpn...` forwards to
    IEEE but keeps the doi.org host in the address bar, so the publisher rules
    never match. Resolving the DOI first keeps the proxy host honest.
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


def is_vpn(url: str) -> bool:
    return "libvpn.scnu.edu.cn" in url


def contains(pattern: re.Pattern[str], *texts: str) -> bool:
    return any(pattern.search(text or "") for text in texts)


# --------------------------------------------------------------------------- #
# Route operations
# --------------------------------------------------------------------------- #


def carsi_logged_in(page) -> bool:
    state = go(page, CARSI)
    url = state.get("url", "")
    return "ds.carsi.edu.cn" in url and "/login" not in url and "Shibboleth.sso" not in url


def vpn_logged_in(page) -> bool:
    state = go(page, VPN_PORTAL)
    return "#!/login" not in state.get("url", "") and "密码" not in state.get("text", "")


def wait_for_auth(page, route: str, seconds: int) -> dict[str, Any]:
    """Front the window and poll until the route is authenticated."""
    front(page)
    deadline = time.time() + max(30, seconds)
    while time.time() < deadline:
        if route == "vpn" and vpn_logged_in(page):
            return {"loggedIn": True, "url": read_state(page).get("url", "")}
        if route == "carsi" and carsi_logged_in(page):
            return {"loggedIn": True, "url": read_state(page).get("url", "")}
        page.wait_for_timeout(3_000)
    return {"loggedIn": False, "url": read_state(page).get("url", "")}


def federate(page, article_url: str) -> dict[str, Any]:
    """Institutional login for the two publishers this plugin knows deeply."""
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
            field.type("South China Normal University", delay=60)
            page.wait_for_timeout(3_000)
            page.get_by_text("South China Normal University", exact=True).first.click(
                timeout=15_000
            )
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
            field.type("South China Normal University", delay=60)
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


def fetch_via_route(page, article_url: str, paper: dict[str, Any], route: str) -> dict[str, Any]:
    resolved = publisher_url(article_url)
    target = vpn_url(resolved) if route == "vpn" else resolved
    if route == "vpn" and not vpn_logged_in(page):
        return {"status": "needs-login", "message": "VPN 会话未登录：先 scnu_browser_login(route=vpn)"}

    state = go(page, target, wait=6_000)
    text, title = state.get("text", ""), state.get("title", "")

    if "#!/login" in state.get("url", "") and route == "vpn":
        return {"status": "needs-login", "message": "VPN 门户要求登录"}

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

    if route == "carsi" and not contains(ENTITLED_RE, text) and contains(PAYWALL_RE, text):
        federation = federate(page, article_url)
        state = go(page, target, wait=6_000)
        text = state.get("text", "")
        if not contains(ENTITLED_RE, text):
            return {
                "status": "paywalled",
                "message": f"机构登录未拿到权限（{federation.get('method')}）",
                "url": state.get("url", ""),
            }

    candidates = pdf_candidates(page, target, paper)
    if route == "vpn":
        candidates = [vpn_url(url) if not is_vpn(url) else url for url in candidates]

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


def action_open(request: dict[str, Any]) -> dict[str, Any]:
    route = request.get("route") or "direct"
    url = request.get("url") or ""
    if not url:
        raise Failure("BAD_ARGS", "url is required")
    ensure_host()
    with sync_playwright() as pw:
        _browser, _context, page = attach(pw)
        target = vpn_url(url) if route == "vpn" else url
        if request.get("front", True):
            front(page)
        state = go(page, target, wait=request.get("wait", 5_000))
        text, title = state.get("text", ""), state.get("title", "")
        return {
            "ok": True,
            "url": state.get("url", target),
            "title": title,
            "route": route,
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
    route = request.get("route") or "carsi"
    minutes = int(request.get("timeoutMinutes") or 6)
    ensure_host()
    with sync_playwright() as pw:
        _browser, _context, page = attach(pw)
        if route == "vpn":
            go(page, VPN_PORTAL, wait=4_000)
        else:
            go(page, ENTRANCE, wait=1_500)
            go(page, CARSI, wait=5_000)
        front(page)
        result = wait_for_auth(page, route, minutes * 60)
        return {
            "ok": True,
            "route": route,
            "loggedIn": result["loggedIn"],
            "url": result["url"],
            "hint": (
                "已认证，可以继续取全文"
                if result["loggedIn"]
                else "超时未认证：窗口仍开着，完成登录后再调用一次 login 或直接 fetch"
            ),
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

    ensure_host()
    with sync_playwright() as pw:
        _browser, _context, page = attach(pw)
        routes = (
            [request["route"]]
            if request.get("route") in ("carsi", "vpn")
            else ["carsi", "vpn"]
        )
        attempts: list[dict[str, Any]] = []
        for route in routes:
            result = fetch_via_route(page, article_url, paper, route)
            if result.get("status") == "downloaded":
                return {
                    "ok": True,
                    "status": "downloaded",
                    "paper": paper,
                    "file": save_pdf(result["bytes"], folder, paper),
                    "route": route,
                    "pdfUrl": result.get("pdfUrl"),
                }
            attempts.append({"route": route, **{k: v for k, v in result.items() if k != "bytes"}})
        return {"ok": True, "status": attempts[-1]["status"], "paper": paper, "attempts": attempts}


def action_stop() -> dict[str, Any]:
    STOP.parent.mkdir(parents=True, exist_ok=True)
    STOP.write_text("stop", encoding="utf-8")
    deadline = time.time() + 15
    while time.time() < deadline and cdp_alive():
        time.sleep(0.5)
    return {"ok": True, "stopped": not cdp_alive()}


def dispatch(request: dict[str, Any]) -> dict[str, Any]:
    op = request.get("op") or ""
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
        print(json.dumps({"ok": False, "error": {"code": error.code, "message": error.message}}))
        return 0
    except PlaywrightError as error:
        print(json.dumps({"ok": False, "error": {"code": "BROWSER", "message": str(error)[:400]}}))
        return 0
    except Exception as error:  # noqa: BLE001 - last boundary before the model
        print(json.dumps({"ok": False, "error": {"code": "INTERNAL", "message": repr(error)[:400]}}))
        return 0
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
