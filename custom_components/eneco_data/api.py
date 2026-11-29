"""Eneco usages client.

Flow:
  1. GET www.eneco.nl/mijn-eneco/api/auth/session with the NextAuth session
     cookie returns an idToken (1hr lifetime) that, together with a static
     apikey header, authorizes GETs to the usages endpoint.
  2. Eneco's server-side token refresh does not work (the session returns
     error=RefreshAccessTokenError with the old idToken once it expires), so
     whenever the idToken is stale this client logs in again itself:
     NextAuth sign-in -> Okta authorize -> Okta IDX (identifier + password)
     -> callback, which sets a fresh session cookie. Cookies are kept in one
     requests.Session, so while the Okta session lives the authorize step is
     silent and no password is sent at all.

Deliberately synchronous (requests) - callers must invoke via
hass.async_add_executor_job.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from datetime import date

import requests

from .const import (
    DEFAULT_ACCOUNT_ID,
    DEFAULT_HEADERS,
    SESSION_COOKIE_NAME,
    SESSION_URL,
    USAGES_URL_TEMPLATE,
)
from .parser import parse_daily_usage

_LOGGER = logging.getLogger(__name__)

ENECO_BASE = "https://www.eneco.nl"
CSRF_URL = f"{ENECO_BASE}/api/auth/csrf"
SIGNIN_URL = f"{ENECO_BASE}/api/auth/signin/okta"
CALLBACK_AFTER_LOGIN = f"{ENECO_BASE}/mijn-eneco/"
OKTA_BASE = "https://inloggen.eneco.nl"
IDX_HEADERS = {
    "Content-Type": "application/ion+json; okta-version=1.0.0",
    "Accept": "application/ion+json; okta-version=1.0.0",
}


class EnecoAuthError(Exception):
    """Raised when we cannot get a valid session (bad credentials etc.)."""


class EnecoApiKeyError(EnecoAuthError):
    """Raised when the usages API rejects the apikey header (401/403)."""


class EnecoApiError(Exception):
    """Raised for any other API failure (download, unexpected response)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class EnecoAccountError(EnecoApiError):
    """Raised when the usages API doesn't know the account (400/404)."""


def _jwt_exp(token: str) -> float:
    """Return the exp claim of a JWT (0 if it cannot be read)."""
    try:
        part = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return float(payload.get("exp", 0))
    except Exception:  # noqa: BLE001
        return 0.0


def _find_remediation(resp: dict, name: str) -> dict | None:
    for item in (resp.get("remediation") or {}).get("value", []):
        if item.get("name") == name:
            return item
    return None


def _idx_messages(resp: dict) -> str:
    msgs = [m.get("message", "") for m in (resp.get("messages") or {}).get("value", [])]
    for item in (resp.get("remediation") or {}).get("value", []):
        for field in item.get("value", []):
            for m in (field.get("messages") or {}).get("value", []):
                msgs.append(m.get("message", ""))
    return "; ".join(m for m in msgs if m) or "no details"


class EnecoClient:
    """Client for the Eneco usages API with automatic (re)login."""

    def __init__(
        self,
        customer_id: str,
        api_key: str,
        session_token: str | None,
        account_id: str = DEFAULT_ACCOUNT_ID,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        self._customer_id = customer_id
        self._account_id = account_id
        self._api_key = api_key
        self._username = username or None
        self._password = password or None
        self._http = requests.Session()
        self._http.headers.update(DEFAULT_HEADERS)
        if session_token:
            self._http.cookies.set(SESSION_COOKIE_NAME, session_token, domain="www.eneco.nl")

    @property
    def has_credentials(self) -> bool:
        return bool(self._username and self._password)

    # ------------------------------------------------------------------ auth

    def _session_token(self) -> str | None:
        chunks = {}
        for c in self._http.cookies:
            if c.name == SESSION_COOKIE_NAME:
                return c.value
            if c.name.startswith(SESSION_COOKIE_NAME + "."):
                chunks[c.name] = c.value
        # NextAuth splits large cookies into .0, .1, ...; join them in order.
        return "".join(v for _, v in sorted(chunks.items())) or None

    def _get_id_token(self) -> str | None:
        """Ask NextAuth for the session; return a still-valid idToken or None."""
        if not self._session_token():
            return None
        resp = self._http.get(SESSION_URL, timeout=30)
        if resp.status_code != 200:
            return None
        try:
            body = resp.json()
        except ValueError:
            return None
        id_token = body.get("idToken")
        if not id_token or body.get("error"):
            _LOGGER.debug("Eneco session not usable (error=%s)", body.get("error"))
            return None
        if _jwt_exp(id_token) < time.time() + 120:
            _LOGGER.debug("Eneco idToken expired")
            return None
        return id_token

    def _idx(self, path_or_url: str, payload: dict) -> dict:
        url = path_or_url if path_or_url.startswith("http") else OKTA_BASE + path_or_url
        resp = self._http.post(url, json=payload, headers=IDX_HEADERS, timeout=30)
        try:
            body = resp.json()
        except ValueError as err:
            raise EnecoApiError(f"Okta returned non-JSON ({resp.status_code})") from err
        if resp.status_code >= 400 and "remediation" not in body:
            raise EnecoAuthError(f"Okta login failed ({resp.status_code}): {_idx_messages(body)}")
        return body

    def login(self) -> None:
        """Log in to Mijn Eneco and store a fresh NextAuth session cookie."""
        # Clear the stale NextAuth cookies but keep Okta's (silent SSO).
        for c in list(self._http.cookies):
            if c.domain.endswith("www.eneco.nl") and "next-auth" in c.name:
                self._http.cookies.clear(c.domain, c.path, c.name)

        csrf = self._http.get(CSRF_URL, timeout=30).json()["csrfToken"]
        resp = self._http.post(
            SIGNIN_URL,
            data={"csrfToken": csrf, "callbackUrl": CALLBACK_AFTER_LOGIN, "json": "true"},
            timeout=30,
        )
        authorize_url = resp.json().get("url")
        if not authorize_url or "inloggen.eneco.nl" not in authorize_url:
            raise EnecoApiError("unexpected NextAuth sign-in response")

        page = self._http.get(authorize_url, timeout=30)
        if self._session_token():
            _LOGGER.info("Eneco login: silent re-authentication via Okta session")
            return

        if not self.has_credentials:
            raise EnecoAuthError(
                "session expired - log in by hand again, or configure your "
                "Mijn Eneco e-mail and password for automatic login"
            )

        html = re.sub(
            r"\\x([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), page.text
        )
        match = re.search(r"stateToken[\"']?\s*[:=]\s*[\"']([^\"']+)[\"']", html)
        if not match:
            raise EnecoApiError("could not find Okta stateToken on login page")

        body = self._idx("/idp/idx/introspect", {"stateToken": match.group(1)})
        password_sent = False
        for _ in range(8):
            _LOGGER.debug(
                "Eneco login step: remediation=%s",
                [r.get("name") for r in (body.get("remediation") or {}).get("value", [])],
            )
            if "success" in body:
                href = body["success"]["href"]
                self._http.get(href, timeout=30)  # follows redirects to the callback
                if not self._session_token():
                    raise EnecoApiError("login finished but no session cookie was set")
                _LOGGER.info("Eneco login: logged in with password")
                return

            handle = body.get("stateHandle")
            if (rem := _find_remediation(body, "identify")) is not None:
                payload = {"identifier": self._username, "stateHandle": handle}
                if any(f.get("name") == "credentials" for f in rem.get("value", [])):
                    payload["credentials"] = {"passcode": self._password}
                    password_sent = True
                body = self._idx(rem["href"], payload)
                continue

            if (
                _find_remediation(body, "challenge-authenticator") is None
                and (rem := _find_remediation(body, "select-authenticator-authenticate")) is not None
            ):
                auth_id = None
                for field in rem.get("value", []):
                    if field.get("name") != "authenticator":
                        continue
                    for opt in field.get("options", []):
                        if opt.get("label", "").lower() in ("password", "wachtwoord"):
                            for f in opt["value"]["form"]["value"]:
                                if f.get("name") == "id":
                                    auth_id = f.get("value")
                if not auth_id:
                    raise EnecoAuthError("Okta offers no password option for this login")
                body = self._idx(rem["href"], {"authenticator": {"id": auth_id}, "stateHandle": handle})
                continue

            if (rem := _find_remediation(body, "challenge-authenticator")) is not None:
                kind = ((body.get("currentAuthenticatorEnrollment") or {}).get("value") or {}).get("type")
                if password_sent:
                    raise EnecoAuthError(f"Eneco rejected the password: {_idx_messages(body)}")
                if kind != "password":
                    raise EnecoAuthError(
                        f"Okta asks for a {kind} verification after the password; "
                        "this is not supported yet"
                    )
                password_sent = True
                body = self._idx(
                    rem["href"], {"credentials": {"passcode": self._password}, "stateHandle": handle}
                )
                continue

            names = [r.get("name") for r in (body.get("remediation") or {}).get("value", [])]
            raise EnecoAuthError(f"Okta login stuck at {names}: {_idx_messages(body)}")

        raise EnecoAuthError("Okta login did not finish")

    # ----------------------------------------------------------------- usage

    def _ensure_id_token(self) -> str:
        id_token = self._get_id_token()
        if id_token:
            return id_token
        self.login()
        id_token = self._get_id_token()
        if not id_token:
            raise EnecoAuthError("logged in, but Eneco returned no valid idToken")
        return id_token

    def fetch_daily_usage(self, first_month: date) -> tuple[dict[str, float], str]:
        """Return ({date: GJ used that day}, current_session_token).

        Logs in again when the session has expired (if credentials are set).
        Raises EnecoAuthError / EnecoApiKeyError when that is not possible,
        EnecoApiError for any other failure.
        """
        try:
            return self._fetch(first_month, self._ensure_id_token())
        except _Unauthorized as err:
            if not self.has_credentials:
                raise EnecoApiKeyError(
                    f"usages request rejected ({err}) - the session or apikey "
                    "is no longer valid"
                ) from None
        # The idToken looked valid but the API refused it: log in once more.
        self.login()
        id_token = self._get_id_token()
        if not id_token:
            raise EnecoAuthError("Eneco returned no valid idToken after login")
        try:
            return self._fetch(first_month, id_token)
        except _Unauthorized as err:
            raise EnecoApiKeyError(
                f"usages request rejected ({err}) after a fresh login - "
                "the apikey is likely outdated, copy a fresh one from mijn-eneco"
            ) from None

    def _fetch(self, first_month: date, id_token: str) -> tuple[dict[str, float], str]:
        url = USAGES_URL_TEMPLATE.format(
            customer_id=self._customer_id, account_id=self._account_id
        )
        headers = {
            **DEFAULT_HEADERS,
            "apikey": self._api_key,
            "Authorization": f"Bearer {id_token}",
        }
        today = date.today()
        month = first_month
        daily: dict[str, float] = {}
        while month <= today:
            resp = requests.get(
                url,
                headers=headers,
                params={
                    "interval": "Day",
                    "aggregation": "Month",
                    "start": month.isoformat(),
                    "extrapolate": "false",
                    "addWeather": "false",
                    "addPreviousYear": "false",
                    "addBudget": "false",
                },
                timeout=30,
            )
            if resp.status_code in (401, 403):
                raise _Unauthorized(resp.status_code)
            if resp.status_code in (400, 404):
                raise EnecoAccountError(
                    f"usages request failed ({resp.status_code}) - "
                    f"check the account number (now {self._account_id})",
                    resp.status_code,
                )
            if resp.status_code != 200:
                raise EnecoApiError(
                    f"usages request failed ({resp.status_code})", resp.status_code
                )
            daily |= parse_daily_usage(resp.json())
            month = (
                date(month.year + 1, 1, 1)
                if month.month == 12
                else month.replace(month=month.month + 1)
            )

        return daily, self._session_token() or ""


class _Unauthorized(Exception):
    """Internal: usages endpoint answered 401/403."""
