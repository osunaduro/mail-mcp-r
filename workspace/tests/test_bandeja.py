"""Adjuntos por la bandeja de entrada, de la herramienta MCP al mensaje MIME."""

from __future__ import annotations

import asyncio
import os
from email import message_from_bytes, policy

import pytest

from mail_core import MailService
from mail_core.providers import imap_smtp
from mcp_server import bandeja, tools
from mcp_server.stdio import mcp
from test_imap_smtp_provider import FakeIMAP4, _build_raw_message
from test_service import _write_config

PDF = b"%PDF-1.4\x00\xff\xfe" * 1000


@pytest.fixture
def bandeja_dir(tmp_path, monkeypatch):
    carpeta = tmp_path / "bandeja-de-entrada"
    carpeta.mkdir()
    monkeypatch.setenv("MAIL_BANDEJA_DIR", str(carpeta))
    return carpeta


@pytest.fixture
def imap(tmp_path, monkeypatch):
    fake = FakeIMAP4({"INBOX": {}, "Drafts": {}, "Sent": {}})
    monkeypatch.setattr(imap_smtp, "_connect_imap", lambda config: fake)
    enviados: list = []
    monkeypatch.setattr(
        imap_smtp.ImapSmtpProvider, "_send", lambda self, msg, to_addrs=None: enviados.append(msg)
    )
    fake.enviados = enviados
    svc = MailService(_write_config(tmp_path))
    monkeypatch.setattr(tools, "_get_service", lambda: svc)
    fake.folders["INBOX"][1] = _build_raw_message(
        "Factura",
        attachments=[
            ("factura.pdf", PDF, "application/pdf"),
            ("image.png", b"UNO", "image/png"),
            ("image.png", b"DOS", "image/png"),
        ],
    )
    return fake


def _call(name, **args):
    return asyncio.run(mcp.call_tool(name, {"alias": "work", **args})).structured_content


MSG = {"folder_id": "INBOX", "message_id": "1"}


def _adjuntos(msg):
    msg = message_from_bytes(msg.as_bytes(), policy=policy.default)
    return [
        (p.get_filename(), p.get_content_type(), p.get_payload(decode=True))
        for p in msg.iter_attachments()
    ]


def test_bajar_todos_los_adjuntos_sin_pisar(imap, bandeja_dir):
    listado = _call("list_attachments", **MSG)["result"]
    rutas = [
        _call("save_attachment", **MSG, attachment_id=a["attachment_id"])["result"]["ruta"]
        for a in listado
    ]
    assert rutas == [
        "bandeja-de-entrada/factura.pdf",
        "bandeja-de-entrada/image.png",
        "bandeja-de-entrada/image (2).png",
    ]
    assert (bandeja_dir / "factura.pdf").read_bytes() == PDF
    assert (bandeja_dir / "image.png").read_bytes() == b"UNO"
    assert (bandeja_dir / "image (2).png").read_bytes() == b"DOS"


@pytest.mark.parametrize("ruta", [
    "c.pdf", "bandeja-de-entrada/c.pdf", "/home/x/Documentos-AI/bandeja-de-entrada/c.pdf",
])
@pytest.mark.parametrize("tool,args", [
    ("send_message", {"to": [{"email": "a@example.com"}], "body_text": "Va"}),
    ("reply_message", {**MSG, "body_text": "Va"}),
    ("forward_message", {**MSG, "recipients": ["a@example.com"], "body_text": "Va",
                         "include_attachments": False}),
])
def test_adjuntar_por_ruta_al_enviar(imap, bandeja_dir, ruta, tool, args):
    (bandeja_dir / "c.pdf").write_bytes(PDF)
    result = _call(tool, **args, attachments=[{"ruta": ruta}])
    assert result["ok"] and result["result"]["sent"]
    [msg] = imap.enviados
    assert _adjuntos(msg) == [("c.pdf", "application/pdf", PDF)]
    assert (bandeja_dir / "c.pdf").exists()


@pytest.mark.parametrize("tool,args", [
    ("save_draft", {"recipients": [{"email": "a@example.com"}]}),
    ("save_reply_draft", {**MSG, "body_text": "Va"}),
])
def test_adjuntar_por_ruta_en_borradores(imap, bandeja_dir, tool, args):
    (bandeja_dir / "sub").mkdir()
    (bandeja_dir / "sub" / "c.docx").write_bytes(PDF)
    result = _call(tool, **args, attachments=[{"ruta": "sub/c.docx", "filename": "Año.docx"}])
    assert result["ok"] and imap.enviados == []
    raw = message_from_bytes(imap.appended[0][2], policy=policy.default)
    [(nombre, tipo, datos)] = _adjuntos(raw)
    assert (nombre, datos) == ("Año.docx", PDF)
    assert tipo.endswith("wordprocessingml.document")


def test_reenviar_conserva_los_adjuntos_y_suma_otros(imap, bandeja_dir):
    (bandeja_dir / "extra.txt").write_bytes(b"hola")
    _call("forward_message", **MSG, recipients=["a@example.com"], body_text="Mirá",
          attachments=[{"ruta": "extra.txt"}])
    [msg] = imap.enviados
    assert [(n, d) for n, _, d in _adjuntos(msg)] == [
        ("factura.pdf", PDF), ("image.png", b"UNO"), ("image.png", b"DOS"), ("extra.txt", b"hola"),
    ]


@pytest.mark.parametrize("ruta", [
    "../secreto.txt", "bandeja-de-entrada/../../secreto.txt", "/etc/passwd", "enlace.txt",
    "no-existe.pdf", "", ".",
])
def test_ruta_invalida_no_envia(imap, bandeja_dir, tmp_path, ruta):
    (tmp_path / "secreto.txt").write_text("x")
    os.symlink(tmp_path / "secreto.txt", bandeja_dir / "enlace.txt")
    result = _call("send_message", to=[{"email": "a@example.com"}], attachments=[{"ruta": ruta}])
    assert result["ok"] is False and result["error"] == "BandejaError"
    assert imap.enviados == []


def test_adjuntos_demasiado_grandes(imap, bandeja_dir, monkeypatch):
    monkeypatch.setattr("mcp_server.bandeja.MAX_BYTES", 10)
    (bandeja_dir / "a").write_bytes(b"123456")
    result = _call("send_message", to=[{"email": "a@example.com"}],
                   attachments=[{"ruta": "a"}, {"ruta": "a"}])
    assert result["error"] == "BandejaError" and imap.enviados == []


@pytest.mark.parametrize("nombre,esperado", [
    ("../../x.pdf", "x.pdf"), ("..\\x.pdf", "x.pdf"), (".bashrc", "bashrc"), ("a/b:c?.pdf", "b_c_.pdf"),
])
def test_nombre_recibido_no_sale_de_la_bandeja(bandeja_dir, nombre, esperado):
    # Directo sobre ``guardar``: algunos Python ya limpian el nombre al parsear.
    assert bandeja.guardar(nombre, b"1") == f"bandeja-de-entrada/{esperado}"
    assert [p.name for p in bandeja_dir.iterdir()] == [esperado]


def test_sin_bandeja_configurada_da_error_claro(imap, monkeypatch):
    monkeypatch.delenv("MAIL_BANDEJA_DIR", raising=False)
    [a, *_] = _call("list_attachments", **MSG)["result"]
    result = _call("save_attachment", **MSG, attachment_id=a["attachment_id"])
    assert result["error"] == "BandejaError" and "MAIL_BANDEJA_DIR" in result["message"]


def test_servicio_rechaza_ruta_sin_contenido(imap):
    """La API REST pasa los adjuntos directo: una ruta no lee el disco ni manda vacío."""
    with pytest.raises(ValueError, match="falta"):
        tools._get_service().send(
            "work", to=[{"email": "a@example.com"}],
            attachments=[{"filename": "x", "ruta": "/etc/passwd"}],
        )
    assert imap.enviados == []
