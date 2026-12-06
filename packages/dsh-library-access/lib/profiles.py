"""dsh-library-access: institution profiles.

A profile is a JSON file that describes one institution's off-campus routes:
where each route logs in, how a logged-in page looks, which hosts may receive
the stored password, and (for a proxy) how a publisher URL is rewritten onto
the proxy. Built-in profiles ship in `institutions/`; a file with the same id
in `<store>/institutions/` replaces the built-in one.

Standard library only, so the profile logic is testable without a browser.
"""

from __future__ import annotations

import json
import os
import string
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PACKAGE = Path(__file__).resolve().parent.parent
BUILTIN_DIR = PACKAGE / "institutions"
ROUTE_KINDS = ("federated", "proxy")
REWRITE_FIELDS = frozenset({"scheme", "host", "host_dash", "path_query", "url", "url_encoded"})
ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


class ProfileError(ValueError):
    """A profile file, or a request naming an institution or route, is invalid."""


def store_dir() -> Path:
    """The plugin's data folder: `<DSH_HOME or ~/.dsh>/storages/dsh-library-access`."""
    home = (os.environ.get("DSH_HOME") or "").strip()
    return (Path(home) if home else Path.home() / ".dsh") / "storages" / "dsh-library-access"


def user_dir() -> Path:
    return store_dir() / "institutions"


@dataclass(frozen=True)
class LoginCheck:
    """What a page looks like once the route is authenticated."""

    url_includes: tuple[str, ...] = ()
    url_excludes: tuple[str, ...] = ()
    text_excludes: tuple[str, ...] = ()

    def satisfied(self, url: str, text: str) -> bool:
        return (
            all(part in url for part in self.url_includes)
            and not any(part in url for part in self.url_excludes)
            and not any(part in text for part in self.text_excludes)
        )


@dataclass(frozen=True)
class LoginForm:
    """Where the stored account may be typed, and optional selectors for its fields."""

    hosts: tuple[str, ...]
    username: str | None = None
    password: str | None = None
    submit: str | None = None

    def allows(self, url: str) -> bool:
        """Only an https page on a listed host ever receives the password."""
        parts = urllib.parse.urlsplit(url)
        return parts.scheme == "https" and parts.hostname in self.hosts


@dataclass(frozen=True)
class Route:
    id: str
    kind: str
    login_url: str
    logged_in: LoginCheck
    form: LoginForm | None
    rewrite: str | None
    proxy_host: str | None

    def rewrite_url(self, url: str) -> str:
        """Put a publisher URL onto this route's proxy; a federated route keeps the URL."""
        if self.rewrite is None:
            return url
        parts = urllib.parse.urlsplit(url)
        return self.rewrite.format_map(
            {
                "scheme": parts.scheme or "https",
                "host": parts.netloc,
                "host_dash": parts.netloc.replace(".", "-"),
                "path_query": (parts.path or "/") + (f"?{parts.query}" if parts.query else ""),
                "url": url,
                "url_encoded": urllib.parse.quote(url, safe=""),
            }
        )

    def is_proxied(self, url: str) -> bool:
        if self.proxy_host is None:
            return False
        host = urllib.parse.urlsplit(url).hostname or ""
        return host == self.proxy_host or host.endswith(f".{self.proxy_host}")


@dataclass(frozen=True)
class Institution:
    id: str
    name: str
    search_name: str
    home: str
    routes: tuple[Route, ...]
    source: str

    def route(self, route_id: str) -> Route:
        for route in self.routes:
            if route.id == route_id:
                return route
        known = ", ".join(route.id for route in self.routes)
        raise ProfileError(f"institution {self.id!r} has no route {route_id!r}; its routes: {known}")


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


def parse_institution(data: Any, source: str) -> Institution:
    """Validate one profile document; every error names the offending field."""
    if not isinstance(data, dict):
        raise ProfileError(f"{source}: the profile must be a JSON object")
    institution_id = _id(data, "id", source)
    routes = data.get("routes")
    if not isinstance(routes, list) or not routes:
        raise ProfileError(f"{source}: routes must be a non-empty list")
    parsed = tuple(_route(entry, f"{source}: routes[{index}]") for index, entry in enumerate(routes))
    ids = [route.id for route in parsed]
    if len(set(ids)) != len(ids):
        raise ProfileError(f"{source}: route ids must be unique, got {ids}")
    return Institution(
        id=institution_id,
        name=_text(data, "name", source),
        search_name=_text(data, "searchName", source),
        home=_https(data, "home", source),
        routes=parsed,
        source=source,
    )


def _route(data: Any, where: str) -> Route:
    if not isinstance(data, dict):
        raise ProfileError(f"{where}: a route must be a JSON object")
    kind = data.get("kind")
    if kind not in ROUTE_KINDS:
        raise ProfileError(f"{where}.kind: must be one of {', '.join(ROUTE_KINDS)}")
    rewrite = data.get("rewrite")
    proxy_host = data.get("proxyHost")
    if kind == "proxy":
        rewrite = _template(data, "rewrite", where)
        proxy_host = _text(data, "proxyHost", where)
    elif rewrite is not None or proxy_host is not None:
        raise ProfileError(f"{where}: rewrite and proxyHost belong to proxy routes only")
    check = data.get("loggedIn")
    if not isinstance(check, dict):
        raise ProfileError(f"{where}.loggedIn: must be an object")
    logged_in = LoginCheck(
        url_includes=_strings(check, "urlIncludes", f"{where}.loggedIn"),
        url_excludes=_strings(check, "urlExcludes", f"{where}.loggedIn"),
        text_excludes=_strings(check, "textExcludes", f"{where}.loggedIn"),
    )
    if not (logged_in.url_includes or logged_in.url_excludes or logged_in.text_excludes):
        raise ProfileError(f"{where}.loggedIn: give at least one of urlIncludes, urlExcludes, textExcludes")
    return Route(
        id=_id(data, "id", where),
        kind=kind,
        login_url=_https(data, "loginUrl", where),
        logged_in=logged_in,
        form=_form(data.get("form"), f"{where}.form"),
        rewrite=rewrite,
        proxy_host=proxy_host,
    )


def _form(data: Any, where: str) -> LoginForm | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ProfileError(f"{where}: must be an object")
    hosts = _strings(data, "hosts", where)
    if not hosts:
        raise ProfileError(f"{where}.hosts: list the login hosts allowed to receive the password")
    selectors = {}
    for key in ("username", "password", "submit"):
        value = data.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ProfileError(f"{where}.{key}: must be a CSS selector string")
        selectors[key] = value
    return LoginForm(hosts=hosts, **selectors)


def _id(data: dict, key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value or not set(value) <= ID_CHARS:
        raise ProfileError(f"{where}.{key}: must be lowercase letters, digits and dashes")
    return value


def _text(data: dict, key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ProfileError(f"{where}.{key}: must be a non-empty string")
    return value


def _https(data: dict, key: str, where: str) -> str:
    value = _text(data, key, where)
    if urllib.parse.urlsplit(value).scheme != "https":
        raise ProfileError(f"{where}.{key}: must be an https URL")
    return value


def _strings(data: dict, key: str, where: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ProfileError(f"{where}.{key}: must be a list of non-empty strings")
    return tuple(value)


def _template(data: dict, key: str, where: str) -> str:
    value = _text(data, key, where)
    fields = {parsed[1] for parsed in string.Formatter().parse(value) if parsed[1] is not None}
    unknown = fields - REWRITE_FIELDS
    if unknown:
        raise ProfileError(f"{where}.{key}: unknown placeholders {sorted(unknown)}; allowed: {sorted(REWRITE_FIELDS)}")
    if not fields & {"host", "host_dash", "url", "url_encoded"}:
        raise ProfileError(f"{where}.{key}: the template must carry the publisher host or URL")
    return value


# --------------------------------------------------------------------------- #
# Loading and choosing
# --------------------------------------------------------------------------- #


def load_institutions(builtin: Path = BUILTIN_DIR, user: Path | None = None) -> tuple[dict[str, Institution], dict[str, str]]:
    """Read built-in profiles, then user profiles that replace them by id.

    A broken built-in profile is a packaging bug and raises. A broken user
    profile is reported in the second mapping (file path -> problem) so the
    other institutions stay usable.
    """
    institutions: dict[str, Institution] = {}
    for path in sorted(builtin.glob("*.json")):
        institution = parse_institution(json.loads(path.read_text(encoding="utf-8")), str(path))
        institutions[institution.id] = institution
    errors: dict[str, str] = {}
    folder = user_dir() if user is None else user
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            institution = parse_institution(json.loads(path.read_text(encoding="utf-8")), str(path))
        except (ProfileError, json.JSONDecodeError, UnicodeDecodeError) as error:
            errors[str(path)] = str(error)
            continue
        institutions[institution.id] = institution
    return institutions, errors


def choose_institution(
    institutions: dict[str, Institution], errors: dict[str, str], requested: str | None, default: str | None
) -> Institution:
    """The requested institution, else the default, else the only one."""
    wanted = requested or default
    if wanted:
        if wanted in institutions:
            return institutions[wanted]
        broken = [f"{path}: {problem}" for path, problem in errors.items() if Path(path).stem == wanted]
        detail = f" (its profile is invalid: {'; '.join(broken)})" if broken else ""
        raise ProfileError(f"unknown institution {wanted!r}{detail}; known: {', '.join(sorted(institutions))}")
    if len(institutions) == 1:
        return next(iter(institutions.values()))
    raise ProfileError(
        "several institutions are configured; pass institution or set LIBRARY_ACCESS_INSTITUTION. "
        f"Known: {', '.join(sorted(institutions))}"
    )
