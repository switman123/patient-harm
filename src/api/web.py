"""Templates, display filters and the CSRF token for the reviewer UI.

Kept apart from routes so the filters (how a stored value is shown) can be tested on their own.
Jinja autoescaping is on for every template: item text and model output are data, never markup.
The CSRF token is an HMAC of the review id under a key made fresh for each server process, so a
form only works on the review it was rendered for, and a restart invalidates every open form.
"""

import hashlib
import hmac
import json
import secrets
from datetime import datetime
from pathlib import Path

from fastapi.templating import Jinja2Templates

HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"
TEMPLATE_DIR = HERE / "templates"

_CSRF_KEY = secrets.token_bytes(32)


def csrf_token(review_id: str) -> str:
    return hmac.new(_CSRF_KEY, ("decision:%s" % review_id.lower()).encode("utf-8"), hashlib.sha256).hexdigest()


def csrf_ok(review_id: str, token: str | None) -> bool:
    return bool(token) and hmac.compare_digest(csrf_token(review_id), token)


def fromjson(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def pretty(value) -> str:
    parsed = fromjson(value)
    if isinstance(parsed, str):
        return parsed
    return json.dumps(parsed, indent=2, ensure_ascii=False, default=str)


def dt(value) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M") + " UTC"
    return "-" if value is None else str(value)


def sev(value) -> str:
    return "-" if value is None else str(value)


def risk(value) -> str:
    # Never "safe": an unrated item is not rated.
    return "not rated" if value is None else str(value)


templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
templates.env.autoescape = True
templates.env.filters.update(fromjson=fromjson, pretty=pretty, dt=dt, sev=sev, risk=risk)
