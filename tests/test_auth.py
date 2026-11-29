"""Owner-only backstop behind Azure's sign-in: only the allowed email reaches the app, over HTTP and WebSocket.
Locally (ALLOWED_EMAILS unset) nothing changes."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import OwnerOnlyMiddleware, principal_allowed
from app.main import app as main_app

OWNER = "sudhir.guleriya@outlook.com"


def make_app():
    return OwnerOnlyMiddleware(main_app)  # reads ALLOWED_EMAILS on every request, so monkeypatch works per test


def test_off_when_no_allowlist(monkeypatch):            # local use unchanged
    monkeypatch.delenv("ALLOWED_EMAILS", raising=False)
    assert TestClient(make_app()).get("/api/health").status_code == 200


def test_allows_live_prefix_and_case():
    assert principal_allowed("live.com#Sudhir.Guleriya@Outlook.com", {OWNER})
    assert principal_allowed(OWNER, {OWNER})
    assert not principal_allowed("someone@outlook.com", {OWNER})
    assert not principal_allowed("live.com#someone@outlook.com", {OWNER})
    assert not principal_allowed(None, {OWNER})
    assert not principal_allowed("", {OWNER})


def test_http_refused_without_owner(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", OWNER)
    c = TestClient(make_app())
    r = c.get("/api/health")
    assert r.status_code == 403 and r.json() == {"detail": "Not allowed"}
    assert c.get("/api/health", headers={"X-MS-CLIENT-PRINCIPAL-NAME": "other@x.com"}).status_code == 403
    assert c.get("/api/health", headers={"X-MS-CLIENT-PRINCIPAL-NAME": OWNER}).status_code == 200


def test_websocket_refused_without_owner(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", OWNER)
    with pytest.raises(WebSocketDisconnect) as e:
        with TestClient(make_app()).websocket_connect("/ws/instant") as ws:
            ws.receive_json()
    assert e.value.code == 1008


def test_real_app_has_the_middleware(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", OWNER)
    assert TestClient(main_app).get("/api/health").status_code == 403


def test_websocket_allowed_for_owner(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", OWNER)
    monkeypatch.setattr("app.api.instant_ws.patterns.maybe_run", lambda: None)
    with TestClient(make_app()).websocket_connect("/ws/instant", headers={"X-MS-CLIENT-PRINCIPAL-NAME": OWNER}) as ws:
        ws.send_json({"type": "start"})
        assert ws.receive_json()["type"] == "session"
        ws.send_json({"type": "stop"})
        assert ws.receive_json()["type"] == "summary"
