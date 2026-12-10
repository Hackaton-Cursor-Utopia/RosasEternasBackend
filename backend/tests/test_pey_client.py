"""Paso 1.4: pey_client (4.11, D13). Nada aquí llama a pey de verdad."""

from __future__ import annotations

import logging
from decimal import Decimal

import pytest
import requests

from app.integrations import pey_client


class _FakeResponse:
    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body
        self.content = b"{}" if body == {} else b"non-empty"

    def json(self) -> dict:
        return self._body


def test_pey_client_bearer_y_timeout(app, monkeypatch):
    captured = {}

    def fake_request(self, method, url, json=None, params=None, timeout=None):
        captured["method"] = method
        captured["url"] = url
        captured["timeout"] = timeout
        captured["auth_header"] = self.headers.get("Authorization")
        return _FakeResponse(200, {"qrId": "q1", "qrString": "abc"})

    monkeypatch.setattr(requests.Session, "request", fake_request)

    result = pey_client.create_qr(Decimal("0.01"), "concepto", 15, 1, {})

    assert captured["method"] == "POST"
    assert captured["url"].endswith("/codi/qr")
    assert captured["timeout"] == 10
    assert captured["auth_header"] == f"Bearer {app.config['PEY_API_KEY']}"
    assert result.codi_qr_id == "q1"
    assert result.qr_string == "abc"


def test_pey_client_reintenta_503(app, monkeypatch):
    responses = [
        _FakeResponse(503, {}),
        _FakeResponse(503, {}),
        _FakeResponse(200, {"qrId": "q2", "qrString": "xyz"}),
    ]
    calls: list[int] = []
    sleeps: list[float] = []

    def fake_request(self, method, url, json=None, params=None, timeout=None):
        calls.append(1)
        return responses[len(calls) - 1]

    monkeypatch.setattr(requests.Session, "request", fake_request)
    monkeypatch.setattr(pey_client.time, "sleep", lambda s: sleeps.append(s))

    result = pey_client.create_qr(Decimal("0.01"), "concepto", 15, 1, {})

    assert len(calls) == 3
    assert sleeps == [0.5, 1.0]
    assert result.codi_qr_id == "q2"


def test_pey_client_no_loguea_llave(app, monkeypatch, caplog):
    def fake_request(self, method, url, json=None, params=None, timeout=None):
        return _FakeResponse(500, {})

    monkeypatch.setattr(requests.Session, "request", fake_request)

    api_key = app.config["PEY_API_KEY"]
    with caplog.at_level(logging.WARNING):
        with pytest.raises(pey_client.PeyError):
            pey_client.create_qr(Decimal("0.01"), "concepto", 15, 1, {})

    for record in caplog.records:
        message = record.getMessage()
        assert api_key not in message
        assert "Bearer" not in message


def test_pey_max_amount(app, monkeypatch):
    def fail_if_called(self, *args, **kwargs):
        raise AssertionError("no debería llamar a pey si el monto excede PEY_MAX_AMOUNT")

    monkeypatch.setattr(requests.Session, "request", fail_if_called)
    app.config["PEY_MAX_AMOUNT"] = "0.01"

    with pytest.raises(pey_client.PeyMaxAmountExceeded):
        pey_client.create_qr(Decimal("5.00"), "concepto", 15, 1, {})
