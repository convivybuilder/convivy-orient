"""The install's site identity — name and address, read from site.json.

Orient ships as an engine other installs adopt, so no module names Convivy's
own site directly: every user-visible mention of "where this site lives"
reads it from here instead. site.json is operator-written, gitignored
config, the same convention as tiers.json and concierge.json (paths.py):
`{"name": "...", "address": "..."}`. An install that never writes the file
gets the neutral default — name "Orient", no address — so the fallback is
always renderable.

Read per call, matching concierge.py's `config()` and authz.py's
`_roles_lowercased()`: full-tier pages render live per request, so an edited
site.json takes effect on the next render, with no restart needed.

site.json is operator-written but still untrusted input to HTML: every
caller must escape the values it returns before embedding them in a page.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from paths import CONFIG_ROOT

CONFIG = Path(os.environ.get("ORIENT_SITE_CONFIG", str(CONFIG_ROOT / "site.json")))

DEFAULT_NAME = "Orient"


def config() -> dict:
    """The site's identity: `{"name": str, "address": str | None}`.

    Falls back to `{"name": "Orient", "address": None}` wherever site.json is
    absent, unreadable, not a JSON object, or missing/non-string on a key.
    """
    name = DEFAULT_NAME
    address = None
    try:
        raw = json.loads(CONFIG.read_text())
    except Exception:
        raw = None
    if isinstance(raw, dict):
        configured_name = raw.get("name")
        if isinstance(configured_name, str) and configured_name.strip():
            name = configured_name.strip()
        configured_address = raw.get("address")
        if isinstance(configured_address, str) and configured_address.strip():
            address = configured_address.strip()
    return {"name": name, "address": address}


def address_or_name() -> str:
    """The configured address, or the name when no address is set — the
    eyebrow's first segment, and the fallback used everywhere a single
    "where this is" token stands in for the site."""
    cfg = config()
    return cfg["address"] or cfg["name"]


def footer_substrate() -> str:
    """The home/overview footer's substrate line: "<name> substrate", or
    "<name> substrate · <address>" when an address is set."""
    cfg = config()
    tail = f" · {cfg['address']}" if cfg["address"] else ""
    return f"{cfg['name']} substrate{tail}"


def footer_name() -> str:
    """The home footer's plain name line: "<name>", or "<name> · <address>"
    when an address is set."""
    cfg = config()
    tail = f" · {cfg['address']}" if cfg["address"] else ""
    return f"{cfg['name']}{tail}"
