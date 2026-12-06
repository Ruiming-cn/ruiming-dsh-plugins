"""dsh-library-access: persistent visible browser host.

One headed Chrome per DSH home, shared by every tool call of the plugin. The
host owns the profile lock for its whole life, exposes CDP on a loopback port,
and exits when the last window closes or the stop file appears.

Usage: python host.py --port 9333 [--url <institution home page>]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from profiles import store_dir

STORE = store_dir()
PROFILE = Path(os.environ.get("LIBRARY_ACCESS_PROFILE") or (STORE / "browser"))
STATE = Path(os.environ.get("LIBRARY_ACCESS_STATE") or (STORE / "state.json"))
# Cookies of the plugin's earlier names, newest first: changing plugins must not mean logging in again.
LEGACY_STATES = (STORE.parent / "dsh-scnu-access" / "state.json", STORE.parent / "dsh-scnu-library" / "state.json")
STOP = STORE / "browser.stop"
META = STORE / "host.json"


def log(message: str) -> None:
    print(f"[host] {message}", flush=True)


def restore_cookies(context) -> None:
    """Put saved session cookies back into the fresh profile.

    Chrome drops session cookies on exit, and an SSO/IdP session is often
    exactly that, so the storage_state() copy is the only durable carrier. On
    the first run the newest legacy state is imported instead, which saves a
    second login after the plugin was renamed.
    """
    for path in (STATE,) if STATE.exists() else LEGACY_STATES:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            cookies = data.get("cookies") or []
            if cookies:
                context.add_cookies(cookies)
                log(f"restored {len(cookies)} cookies from {path.name}")
                return
        except Exception as error:  # noqa: BLE001 - stale state must not block
            log(f"could not restore {path.name}: {error}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("LIBRARY_ACCESS_PORT") or 9333))
    parser.add_argument("--url", default="")
    args = parser.parse_args()

    STORE.mkdir(parents=True, exist_ok=True)
    if STOP.exists():
        STOP.unlink()

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(PROFILE),
            channel=os.environ.get("LIBRARY_ACCESS_CHANNEL") or "chrome",
            headless=False,
            accept_downloads=True,
            viewport={"width": 1440, "height": 920},
            locale="zh-CN",
            args=[
                "--no-first-run",
                "--no-default-browser-check",
                f"--remote-debugging-port={args.port}",
                "--window-size=1440,920",
                "--window-position=120,50",
            ],
        )
        restore_cookies(context)

        page = context.pages[0] if context.pages else context.new_page()
        if args.url:
            try:
                page.goto(args.url, wait_until="domcontentloaded", timeout=60_000)
            except Exception as error:  # noqa: BLE001 - the window is the point
                log(f"start page failed: {error}")

        META.write_text(
            json.dumps({"pid": os.getpid(), "port": args.port, "startedAt": time.time()}),
            encoding="utf-8",
        )
        log(f"READY port={args.port} url={page.url}")

        try:
            while not STOP.exists():
                time.sleep(1)
                if not context.pages:
                    log("last window closed")
                    break
        except KeyboardInterrupt:
            pass
        finally:
            try:
                context.storage_state(path=str(STATE))
                log(f"saved {STATE}")
            except Exception as error:  # noqa: BLE001 - best effort
                log(f"could not save state: {error}")
            try:
                context.close()
            except Exception:  # noqa: BLE001 - cleanup
                pass
            META.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
