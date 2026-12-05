"""Tests for the host-name check that guards against DNS rebinding."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api.hosts import AllowedHostsMiddleware, allowed_hosts_from_env, host_name


def _client(allowed: list[str] | None = None) -> TestClient:
    app = FastAPI()
    app.add_middleware(
        AllowedHostsMiddleware,
        allowed=allowed or ["localhost", "127.0.0.1", "::1"],
    )

    @app.get("/ping")
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    return TestClient(app)


@pytest.mark.parametrize(
    ("header", "name"),
    [
        ("localhost:8001", "localhost"),
        ("127.0.0.1", "127.0.0.1"),
        ("[::1]:8001", "::1"),
        ("[::1]", "::1"),
        ("Plot.Example.org", "plot.example.org"),
        ("", ""),
    ],
)
def test_host_name_drops_the_port(header, name):
    assert host_name(header) == name


@pytest.mark.parametrize("host", ["localhost:8001", "127.0.0.1:8001", "[::1]:8001"])
def test_loopback_names_are_accepted(host):
    response = _client().get("/ping", headers={"host": host})
    assert response.status_code == 200


@pytest.mark.parametrize("host", ["attacker.example", "localhost.attacker.example", ""])
def test_other_names_are_refused(host):
    response = _client().get("/ping", headers={"host": host})
    assert response.status_code == 400


def test_websockets_to_other_names_are_refused():
    client = _client()
    with client.websocket_connect("/ws", headers={"host": "localhost"}) as ws:
        assert ws.receive_text() == "hello"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers={"host": "attacker.example"}):
            pass


def test_extra_names_and_wildcards(monkeypatch):
    monkeypatch.setenv("QIMCHI_ALLOWED_HOSTS", "plot.example.org, *.lab.example ")
    allowed = allowed_hosts_from_env()
    client = _client(allowed)
    assert client.get("/ping", headers={"host": "localhost"}).status_code == 200
    assert client.get("/ping", headers={"host": "plot.example.org"}).status_code == 200
    assert client.get("/ping", headers={"host": "a.lab.example"}).status_code == 200
    assert client.get("/ping", headers={"host": "lab.example"}).status_code == 400


def test_star_accepts_any_name(monkeypatch):
    monkeypatch.setenv("QIMCHI_ALLOWED_HOSTS", "*")
    client = _client(allowed_hosts_from_env())
    assert client.get("/ping", headers={"host": "anything"}).status_code == 200


def test_the_app_checks_host_names():
    import main

    client = TestClient(main.app)
    assert (
        client.get("/health", headers={"host": "attacker.example"}).status_code == 400
    )
