"""Encabezados de vínculo, autenticación y respuesta automática, y Message-ID."""

from __future__ import annotations

import pytest

from mail_core.config.config import AccountConfig
from mail_core.domain import Draft, Recipient
from mail_core.providers.imap_smtp import ImapSmtpProvider

NUESTRO = "mx.nuestro.example"


def _raw(*headers: str) -> bytes:
    base = ["From: Cliente <cliente@dominio.example>", "To: clientes@nuestra.example", "Subject: hola"]
    return ("\r\n".join([*headers, *base]) + "\r\n\r\ncuerpo\r\n").encode()


def _parse(*headers: str, authserv_id: str | None = NUESTRO) -> dict:
    return ImapSmtpProvider._parse_message(_raw(*headers), "INBOX", "1", authserv_id).to_dict()


def _auth(*headers: str) -> dict | None:
    return _parse(*headers)["autenticacion"]


VACIA = {"spf": None, "dkim": None, "dmarc": None}


def test_authentication_results_del_nuestro():
    header = (
        f"Authentication-Results: {NUESTRO};\r\n"
        "\tdkim=pass (2048-bit key; unprotected) header.d=dominio.example header.b=\"Ab/c+9\";\r\n"
        "\tspf=softfail (no autorizado) smtp.mailfrom=cliente@dominio.example;\r\n"
        "\tarc=none smtp.remote-ip=2a02:4780::1;\r\n"
        "\tdmarc=fail (p=none dis=none) header.from=dominio.example"
    )
    assert _auth(header) == {"spf": "softfail", "dkim": "pass", "dmarc": "fail"}


def test_sin_authentication_results():
    assert _auth() == VACIA


def test_sin_authserv_id_configurado_es_null():
    header = f"Authentication-Results: {NUESTRO}; dmarc=pass"
    assert _parse(header, authserv_id=None)["autenticacion"] is None


def test_se_ignora_el_de_otro_authserv_id():
    falso = "Authentication-Results: mx.atacante.example; spf=pass; dkim=pass; dmarc=pass"
    assert _auth(falso) == VACIA
    propio = f"Authentication-Results: {NUESTRO}; dmarc=fail"
    assert _auth(falso, propio) == {"spf": None, "dkim": None, "dmarc": "fail"}


@pytest.mark.parametrize(
    ("authserv_id", "coincide"),
    [
        ("de-fra-smtpin4.hostinger.io", True),
        ("fr-int-smtpin39.hostinger.io", True),
        ("de-fra-smtpin4.hostinger.io.atacante.example", False),
        ("atacante.example.de-fra-smtpin4.hostinger.io", False),
        ("mx.hostinger.io", False),
    ],
)
def test_authserv_id_con_comodin(authserv_id, coincide):
    header = f"Authentication-Results: {authserv_id}; dmarc=pass"
    auth = _parse(header, authserv_id="*-smtpin*.hostinger.io")["autenticacion"]
    assert auth["dmarc"] == ("pass" if coincide else None)


def test_vale_el_nuestro_de_mas_arriba():
    arriba = f"Authentication-Results: {NUESTRO.upper()} 1; dmarc=fail"
    abajo = f"Authentication-Results: {NUESTRO}; spf=pass; dkim=pass; dmarc=pass"
    assert _auth(arriba, abajo) == {"spf": None, "dkim": None, "dmarc": "fail"}


@pytest.mark.parametrize(
    "resinfo",
    [
        'spf=fail smtp.mailfrom="x;dmarc=pass"@atacante.example',
        "spf=fail (helo=x; dmarc=pass (anidado; dkim=pass)) smtp.mailfrom=a@b",
    ],
)
def test_texto_del_remitente_no_inyecta_resultados(resinfo):
    auth = _auth(f"Authentication-Results: {NUESTRO}; {resinfo}")
    assert auth == {"spf": "fail", "dkim": None, "dmarc": None}


def test_varias_firmas_dkim_y_valores_desconocidos():
    header = f"Authentication-Results: {NUESTRO}; dkim=fail; dkim=pass; dmarc=temperror"
    assert _auth(header) == {"spf": None, "dkim": "pass", "dmarc": None}


def test_in_reply_to_y_references():
    data = _parse(
        "In-Reply-To: <abc@nuestra.example>",
        "References: <raiz@nuestra.example> <abc@nuestra.example>",
    )
    assert data["in_reply_to"] == "<abc@nuestra.example>"
    assert data["references"] == "<raiz@nuestra.example> <abc@nuestra.example>"
    assert data["auto_submitted"] is False
    assert _parse()["in_reply_to"] is None


def test_respuesta_de_vacaciones():
    data = _parse(
        "Auto-Submitted: auto-replied (vacation)",
        "Precedence: bulk",
        "X-Autoreply: yes",
    )
    assert data["auto_submitted"] is True


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Auto-Submitted: no", False),
        ("Auto-Submitted: No (persona)", False),
        ("Auto-Submitted: auto-generated", True),
        ("Precedence: list", True),
        ("Precedence: Auto_Reply", True),
        ("Precedence: first-class", False),
        ("X-Autorespond: 1", True),
    ],
)
def test_auto_submitted(header, expected):
    assert _parse(header)["auto_submitted"] is expected


def test_send_devuelve_el_message_id_con_el_dominio_de_la_casilla(monkeypatch):
    config = AccountConfig(
        alias="c",
        name="c",
        provider="imap_smtp",
        options={"username": "clientes@nuestra.example", "save_sent": False},
    )
    provider = ImapSmtpProvider(config)
    enviados = []
    monkeypatch.setattr(provider, "_send", lambda msg, **_: enviados.append(msg))

    result = provider.send(
        Draft(recipients=[Recipient(email="a@b.example")], subject="x", body_text="y")
    ).to_dict()

    assert result["internet_message_id"] == enviados[0]["Message-ID"]
    assert result["internet_message_id"].endswith("@nuestra.example>")
