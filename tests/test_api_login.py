"""Tests for the automatic Mijn Eneco login in EnecoClient (no network)."""

from datetime import date

import pytest

from custom_components.eneco_data import api
from custom_components.eneco_data.const import SESSION_COOKIE_NAME

IDENTIFY = {
    "stateHandle": "h",
    "remediation": {
        "value": [
            {"name": "identify", "href": "/idp/idx/identify", "value": [{"name": "identifier"}]}
        ]
    },
}
SELECT = {
    "name": "select-authenticator-authenticate",
    "href": "/idp/idx/challenge",
    "value": [
        {
            "name": "authenticator",
            "options": [
                {"label": "Email", "value": {"form": {"value": [{"name": "id", "value": "E"}]}}},
                {"label": "Password", "value": {"form": {"value": [{"name": "id", "value": "P"}]}}},
            ],
        }
    ],
}
CHOOSE = {"stateHandle": "h", "remediation": {"value": [SELECT]}}
# Okta offers the password challenge and the authenticator choice together.
CHALLENGE = {
    "stateHandle": "h",
    "currentAuthenticatorEnrollment": {"value": {"type": "password"}},
    "remediation": {
        "value": [
            {"name": "challenge-authenticator", "href": "/idp/idx/challenge/answer", "value": []},
            SELECT,
        ]
    },
}
REJECTED = {**CHALLENGE, "messages": {"value": [{"message": "Authentication failed"}]}}
SUCCESS = {"success": {"href": "https://inloggen.eneco.nl/login/token/redirect?stateToken=x"}}


class _Resp:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        return self._json


def _client(idx_responses, username="user@example.com", password="secret"):
    client = api.EnecoClient("1", "key", None, "1", username, password)
    sent = []

    def fake_idx(path, payload):
        sent.append((path.rsplit("/", 1)[-1], payload))
        return idx_responses.pop(0)

    def fake_get(url, **kwargs):
        if url.endswith("/csrf"):
            return _Resp(json_data={"csrfToken": "csrf"})
        if "/authorize" in url:
            return _Resp(text="var config = {stateToken: 'abc\\x2Ddef'};")
        if "/login/token/redirect" in url:
            client._http.cookies.set(SESSION_COOKIE_NAME, "new-session", domain="www.eneco.nl")
            return _Resp()
        raise AssertionError(url)

    def fake_post(url, **kwargs):
        return _Resp(json_data={"url": "https://inloggen.eneco.nl/oauth2/x/v1/authorize?a=1"})

    client._idx = fake_idx
    client._http.get = fake_get
    client._http.post = fake_post
    return client, sent


def test_login_with_password():
    client, sent = _client([IDENTIFY, CHOOSE, CHALLENGE, SUCCESS])

    client.login()

    assert [step for step, _ in sent] == ["introspect", "identify", "challenge", "answer"]
    assert sent[0][1] == {"stateToken": "abc-def"}
    assert sent[2][1]["authenticator"] == {"id": "P"}
    assert sent[3][1]["credentials"] == {"passcode": "secret"}
    assert client._session_token() == "new-session"


def test_rejected_password_is_sent_only_once():
    client, sent = _client([IDENTIFY, CHOOSE, CHALLENGE, REJECTED])

    with pytest.raises(api.EnecoAuthError, match="rejected the password"):
        client.login()

    assert sum(1 for _, payload in sent if "credentials" in payload) == 1


def test_expired_session_without_credentials_asks_for_reauth():
    client, _ = _client([], username=None, password=None)

    with pytest.raises(api.EnecoAuthError, match="session expired"):
        client.fetch_daily_usage(date(2026, 1, 1))
