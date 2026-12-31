"""Bandeja de entrada: intercambio de archivos entre el chat y el correo.

Es la ÚNICA carpeta del host que ve el servidor (lectura y escritura), la misma
que usa ``whatsapp-mcp``. Evita pasar archivos en base64 por la conversación:

- Para mandar un archivo se copia acá y se adjunta por ``ruta``.
- Los adjuntos recibidos se guardan acá con ``save_attachment``.

Toda ruta que venga de afuera se resuelve (``..``, enlaces simbólicos) y se
rechaza si queda fuera de la bandeja. Solo la usan las herramientas MCP: la API
REST no acepta rutas, así un token de servicio filtrado no sirve para sacar
archivos del disco.
"""

from __future__ import annotations

import mimetypes
import os
import re
from pathlib import Path
from typing import Any

from mail_core import MailCoreError

# Nombre de la carpeta tal como la ven los otros conectores.
BANDEJA_NOMBRE = "bandeja-de-entrada"

# Tope por mensaje. Los servidores suelen aceptar 25 MB ya codificados, y
# base64 agranda un 37 %.
MAX_BYTES = 18 * 1024 * 1024

# La imagen Docker slim no trae /etc/mime.types y ``mimetypes`` no conoce estos.
_MIME_EXTRA = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".webp": "image/webp",
    ".dwg": "application/acad",
}


class BandejaError(MailCoreError):
    """Error al leer o guardar un archivo de la bandeja de entrada."""


def _raiz() -> Path:
    configurada = os.environ.get("MAIL_BANDEJA_DIR", "")
    if not configurada or not Path(configurada).is_dir():
        raise BandejaError(
            "La bandeja de entrada no está disponible en el servidor de correo: "
            "falta configurar MAIL_BANDEJA_DIR o montar la carpeta."
        )
    return Path(configurada).resolve()


def resolver_ruta(ruta: str) -> Path:
    """Ruta real de un archivo de la bandeja.

    Acepta ``x.pdf``, ``bandeja-de-entrada/x.pdf`` (como la ven los otros
    conectores) o la ruta completa del host que contenga esa carpeta.
    """
    base = _raiz()
    relativa = str(ruta or "").strip().replace("\\", "/")
    marca = f"{BANDEJA_NOMBRE}/"
    if relativa.startswith(marca):
        relativa = relativa[len(marca):]
    elif f"/{marca}" in relativa:
        relativa = relativa.split(f"/{marca}", 1)[1]
    if not relativa or "\0" in relativa or relativa.startswith("/"):
        raise BandejaError(
            f"'{ruta}' no es un archivo de la bandeja de entrada. Copialo primero a "
            f"{BANDEJA_NOMBRE}/ y pasá su nombre."
        )
    real = (base / relativa).resolve()
    if not real.is_relative_to(base):
        raise BandejaError(f"'{ruta}' queda fuera de la bandeja de entrada.")
    if not real.is_file():
        raise BandejaError(f"No existe el archivo '{relativa}' en {BANDEJA_NOMBRE}/.")
    return real


def _tipo(nombre: str) -> str:
    extra = _MIME_EXTRA.get(Path(nombre).suffix.lower())
    return extra or mimetypes.guess_type(nombre)[0] or "application/octet-stream"


def cargar_adjuntos(attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Reemplaza cada adjunto con ``ruta`` por su contenido; el resto no cambia."""
    if not attachments:
        return attachments
    cargados: list[dict[str, Any]] = []
    total = 0
    for adjunto in attachments:
        if "ruta" not in adjunto:
            cargados.append(adjunto)
            continue
        if adjunto.get("data") is not None or adjunto.get("data_base64") is not None:
            raise BandejaError("Cada adjunto lleva 'ruta' o contenido, no ambos.")
        archivo = resolver_ruta(adjunto["ruta"])
        try:
            total += archivo.stat().st_size
            if total > MAX_BYTES:
                raise BandejaError(
                    f"Los adjuntos superan el máximo de {MAX_BYTES // 1048576} MB por mensaje."
                )
            contenido = archivo.read_bytes()
        except OSError as exc:
            raise BandejaError(f"No se pudo leer '{archivo.name}' de la bandeja.") from exc
        nombre = adjunto.get("filename") or archivo.name
        cargados.append({
            "filename": nombre,
            "data": contenido,
            "content_type": adjunto.get("content_type") or _tipo(archivo.name),
        })
    return cargados


def _sanear(nombre: str) -> str:
    """Nombre seguro: sin carpetas, sin caracteres raros, sin punto inicial."""
    base = nombre.replace("\\", "/").rsplit("/", 1)[-1]
    limpio = re.sub(r"[^\w ._()\-]", "_", base).lstrip(". ").strip()
    ruta = Path(limpio or "adjunto")
    return ruta.stem[:100] + ruta.suffix[:20]


def guardar(nombre: str, contenido: bytes) -> str:
    """Guarda un archivo nuevo sin pisar ninguno (``x.pdf`` → ``x (2).pdf``).

    Devuelve la ruta como la ven los otros conectores.
    """
    base = _raiz()
    limpio = Path(_sanear(nombre))
    for i in range(1, 1000):
        final = limpio.name if i == 1 else f"{limpio.stem} ({i}){limpio.suffix}"
        destino = base / final
        try:
            archivo = open(destino, "xb")
        except FileExistsError:
            continue
        except OSError as exc:
            raise BandejaError("No se pudo escribir en la bandeja de entrada.") from exc
        try:
            with archivo:
                archivo.write(contenido)
        except OSError as exc:
            destino.unlink(missing_ok=True)  # no dejar un archivo a medias
            raise BandejaError("No se pudo escribir en la bandeja de entrada.") from exc
        return f"{BANDEJA_NOMBRE}/{final}"
    raise BandejaError(f"Hay demasiados archivos llamados '{limpio.name}' en la bandeja.")
