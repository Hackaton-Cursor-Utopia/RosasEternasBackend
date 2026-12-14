"""pey_client contra la documentación (codi-pey-api.md). Nada llama a pey."""

from __future__ import annotations

import json
import logging
from decimal import Decimal

import pytest
import requests

from app.integrations import pey_client
from app.integrations.pey_client import PaymentNotice, PeyError, PeyPayloadError


class _Response:
    def __init__(self, status: int, body=None, headers=None) -> None:
        self.status_code = status
        self.content = json.dumps(body if body is not None else {}).encode()
        self.headers = headers or {}


@pytest.fixture()
def http(monkeypatch, app):
    """Sustituye requests: guarda cada llamada y responde en orden."""

    class Fake:
        def __init__(self):
            self.calls, self.replies, self.sleeps = [], [], []

        def request(self, session, method, url, **kwargs):
            self.calls.append(
                {"method": method, "url": url, "headers": dict(session.headers), **kwargs}
            )
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

    fake = Fake()
    monkeypatch.setattr(requests.Session, "request", lambda s, m, u, **kw: fake.request(s, m, u, **kw))
    monkeypatch.setattr(pey_client.time, "sleep", fake.sleeps.append)
    with app.app_context():
        yield fake


def _qr(amount="0.01", **kwargs):
    options = {"num_ref": 1234, "expiration_seconds": 900, "metadata": {"saleId": 1234, "paymentId": 7}}
    options.update(kwargs)
    return pey_client.create_qr(Decimal(amount), "Dulce Eternidad #1234", **options)


QR_OK = _Response(201, {"id": "35f8361d2b", "qrString": '{"TYP":20, "x": 1}', "qrImage": None})


def test_crear_qr_segun_documentacion(app, http):
    http.replies = [QR_OK]
    result = _qr("350.10")
    call = http.calls[0]
    assert call["method"] == "POST" and call["url"] == "https://pey.invalid/codi/qr"
    assert call["headers"]["Authorization"] == f"Bearer {app.config['PEY_API_KEY']}"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["timeout"] == 10 and call["allow_redirects"] is False
    raw = call["data"].decode()
    assert '"amount": 350.10' in raw  # número JSON exacto, no string ni float
    body = json.loads(raw)
    assert body == {
        "amount": 350.1,
        "concept": "Dulce Eternidad #1234",
        "expiration": 900,
        "numRef": "1234",
        "metadata": {"saleId": "1234", "paymentId": "7"},
    }
    assert result.codi_qr_id == "35f8361d2b"
    assert result.qr_string == '{"TYP":20, "x": 1}'  # tal cual, sin reformatear


def test_concept_se_corta_a_40(http):
    http.replies = [QR_OK]
    pey_client.create_qr(Decimal("0.01"), "x" * 60, num_ref=1, expiration_seconds=0)
    assert len(json.loads(http.calls[0]["data"])["concept"]) == 40


@pytest.mark.parametrize(
    "kwargs",
    [{"expiration_seconds": 359}, {"num_ref": 12345678}, {"num_ref": "12a"}],
)
def test_qr_valida_antes_de_llamar(http, kwargs):
    with pytest.raises(pey_client.PeyValidationError):
        _qr(**kwargs)
    assert http.calls == []


@pytest.mark.parametrize("amount", ["0", "-1", "0.001"])
def test_montos_invalidos(http, amount):
    with pytest.raises(pey_client.PeyValidationError):
        _qr(amount)
    assert http.calls == []


def test_push_segun_documentacion(http):
    http.replies = [_Response(200, {"transactionId": "01TX", "codiId": "1" * 20})]
    result = pey_client.create_push(
        Decimal("0.01"), "Dulce Eternidad #1", "5512345678", num_ref=1, expiration_seconds=360
    )
    body = json.loads(http.calls[0]["data"])
    assert http.calls[0]["url"].endswith("/codi/pn")
    assert body["phoneNumber"] == "5512345678" and "phone" not in body
    assert body["numRef"] == "1" and body["expiration"] == 360
    assert result.transaction_id == "01TX" and result.codi_id == "1" * 20


@pytest.mark.parametrize(
    "amount,phone,seconds",
    [("0.01", "551234567", 360), ("0.01", "+525512345678", 360), ("0.01", "5512345678", 0),
     ("1000000.01", "5512345678", 360)],
)
def test_push_valida_antes_de_llamar(app, http, amount, phone, seconds):
    app.config["PEY_MAX_AMOUNT"] = "0"
    with pytest.raises(pey_client.PeyValidationError):
        pey_client.create_push(Decimal(amount), "c", phone, num_ref=1, expiration_seconds=seconds)
    assert http.calls == []


@pytest.mark.parametrize("status", [500, 503])
def test_post_no_se_repite_tras_5xx(http, status):
    http.replies = [_Response(status)]
    with pytest.raises(PeyError) as error:
        _qr()
    assert error.value.retriable and len(http.calls) == 1


@pytest.mark.parametrize("exc", [requests.Timeout(), requests.ConnectionError()])
def test_post_no_se_repite_tras_timeout_o_red(http, exc):
    http.replies = [exc]
    with pytest.raises(PeyError) as error:
        _qr()
    assert error.value.retriable and len(http.calls) == 1


def test_post_reintenta_429_con_espera(http):
    http.replies = [_Response(429), _Response(429, headers={"Retry-After": "2"}), QR_OK]
    assert _qr().codi_qr_id == "35f8361d2b"
    assert len(http.calls) == 3 and http.sleeps == [0.5, 2.0]


def test_400_no_se_reintenta_y_no_es_retriable(http):
    http.replies = [_Response(400, {"detalle": "algo"})]
    with pytest.raises(PeyError) as error:
        _qr()
    assert error.value.status == 400 and not error.value.retriable and len(http.calls) == 1


def test_get_reintenta_503_y_timeout(http):
    http.replies = [_Response(503), requests.Timeout(), _Response(200, {"id": "t1"})]
    assert pey_client.get_transaction("t1") == {"id": "t1"}
    assert http.sleeps == [0.5, 1.0]


def test_get_se_rinde_tras_dos_reintentos(http):
    http.replies = [_Response(503)] * 3
    with pytest.raises(PeyError):
        pey_client.get_transaction("t1")
    assert len(http.calls) == 3


def test_listado_paginado_con_next_token(http):
    http.replies = [
        _Response(200, {"items": [{"id": "a"}], "nextToken": "p/2+="}),
        _Response(200, {"items": [{"id": "b"}], "nextToken": None}),
    ]
    assert [t["id"] for t in pey_client.list_transactions()] == ["a", "b"]
    assert http.calls[0]["url"].endswith("/transaction/api-key") and http.calls[0]["params"] is None
    assert http.calls[1]["params"] == {"nextToken": "p/2+="}  # requests lo codifica


def test_transacciones_de_un_qr(http):
    http.replies = [_Response(200, {"items": [], "nextToken": None})]
    assert pey_client.qr_transactions("35f8/../x") == []
    assert http.calls[0]["url"].endswith("/transaction/codi/qr/35f8%2F..%2Fx")


def test_listado_con_token_repetido_falla(http):
    http.replies = [_Response(200, {"items": [], "nextToken": "x"})] * 2
    with pytest.raises(PeyError):
        pey_client.list_transactions()


def test_respuesta_sin_qr_es_error(http):
    http.replies = [_Response(201, {"id": "x"})]
    with pytest.raises(PeyError):
        _qr()


def test_no_registra_llave_ni_datos(app, http, caplog):
    http.replies = [_Response(200, {"transactionId": "t", "codiId": "c"}), _Response(500)]
    with caplog.at_level(logging.DEBUG):
        pey_client.create_push(Decimal("0.01"), "c", "5512345678", num_ref=1)
        with pytest.raises(PeyError):
            _qr()
    assert caplog.records, "se esperaban logs de método, ruta y estado"
    text = " ".join(record.getMessage() for record in caplog.records)
    for secret in (app.config["PEY_API_KEY"], "Bearer", "Authorization", "5512345678"):
        assert secret not in text


def test_pey_max_amount(app, http):
    app.config["PEY_MAX_AMOUNT"] = "0.01"
    with pytest.raises(pey_client.PeyMaxAmountExceeded):
        _qr("5.00")
    assert http.calls == []
    http.replies = [QR_OK]
    _qr("0.01")


def test_sin_api_key_no_se_llama(app, http):
    app.config["PEY_API_KEY"] = ""
    with pytest.raises(pey_client.PeyNotConfigured):
        _qr()
    assert http.calls == []


def test_notice_desde_el_ejemplo_documentado():
    event = {
        "type": "codi.qr.payment_received",
        "amount": 150,
        "apiKeyId": "01M3QMMR6X9CBVDY1SF3G8QWNW",
        "codiQrId": "35a13c183a",
        "concept": "(dev) Order 345",
        "datePaid": 1790724818,
        "numRef": "34567",
        "transactionId": "01M3QR8H0RH0XBCKYYD242YXNV",
        "metadata": {"trackingKey": "0192191042", "externalMetadata": {"orderId": "12345"}},
    }
    notice = PaymentNotice.from_webhook(event)
    assert notice.amount == Decimal("150.00") and notice.codi_qr_id == "35a13c183a"
    assert notice.num_ref == "34567" and notice.tracking_key == "0192191042"
    assert notice.metadata == {"orderId": "12345"} and notice.date_paid.year == 2026


@pytest.mark.parametrize("change", [{"amount": None}, {"amount": "mucho"}, {"transactionId": ""}, {"type": "x"}])
def test_notice_invalido(change):
    event = {"type": "codi.qr.payment_received", "amount": 1, "transactionId": "t", **change}
    with pytest.raises(PeyPayloadError):
        PaymentNotice.from_webhook(event)


def test_notice_desde_transaccion():
    base = {"id": "t1", "amount": 10.5, "status": "PAID", "paymentMethod": "CODI",
            "payableType": "API_CODI_QR", "payableId": "idc1", "datePaid": 1790724818}
    notice = PaymentNotice.from_transaction(base)
    assert notice.codi_qr_id == "idc1" and notice.amount == Decimal("10.50")
    assert PaymentNotice.from_transaction({**base, "status": "PENDING"}) is None
    assert PaymentNotice.from_transaction({**base, "paymentMethod": "CARD"}) is None
    assert PaymentNotice.from_transaction({**base, "payableType": "PAYMENT_LINK"}) is None


@pytest.mark.parametrize(
    "status,ok,fragment",
    [(200, True, "OK"), (401, False, "401"), (429, False, "429"), (503, False, "503")],
)
def test_check_api_key(http, status, ok, fragment):
    http.replies = [_Response(status, {"items": [{"metadata": {"clabe": "999180000000000001"}}]})]
    result = pey_client.check_api_key()
    assert (result.ok, result.status) == (ok, status) and fragment in result.message
    assert [c["method"] for c in http.calls] == ["GET"]


def test_cli_pey_check_ok_sin_mostrar_secretos(app, http):
    http.replies = [_Response(200, {"items": [{"metadata": {"clabe": "999180000000000001"}}]})]
    result = app.test_cli_runner().invoke(args=["pey-check"])
    assert result.exit_code == 0, result.output
    assert "200" in result.output and "OK" in result.output
    assert app.config["PEY_API_KEY"] not in result.output and "012180" not in result.output
    assert http.calls[0]["url"] == "https://pey.invalid/transaction/api-key"
    assert len(http.calls) == 1 and http.calls[0]["method"] == "GET"


@pytest.mark.parametrize(
    "reply,fragment",
    [(_Response(401), "401"), (requests.ConnectionError("detalle interno"), "Error de red"),
     (requests.Timeout(), "Error de red")],
)
def test_cli_pey_check_errores(app, http, reply, fragment):
    http.replies = [reply]
    result = app.test_cli_runner().invoke(args=["pey-check"])
    assert result.exit_code == 1 and fragment in result.output
    assert app.config["PEY_API_KEY"] not in result.output and len(http.calls) == 1


def test_cli_pey_check_sin_llave(app, http):
    app.config["PEY_API_KEY"] = ""
    result = app.test_cli_runner().invoke(args=["pey-check"])
    assert result.exit_code == 1 and "PEY_API_KEY" in result.output and http.calls == []


def test_cli_pey_smoke_exige_confirmacion(app, http):
    result = app.test_cli_runner().invoke(args=["pey-smoke"])
    assert result.exit_code == 1 and http.calls == []
