"""Lectura de encabezados de autenticación y de respuesta automática.

Funciones puras, sin E/S. No se usa ``authres``: su parser es estricto y
rechaza encabezados reales enteros (p. ej. una IPv6 sin comillas), y acá solo
hacen falta el authserv-id y el resultado de tres métodos.
"""

from __future__ import annotations

import re
from email.message import Message as EmailHeaders

_RESULTS = frozenset({"pass", "fail", "softfail", "neutral", "none"})
_METHOD_RE = re.compile(r"\s*(spf|dkim|dmarc)\s*(?:/\s*\d+\s*)?=\s*([a-z]+)", re.IGNORECASE)
_BULK_PRECEDENCE = frozenset({"bulk", "junk", "list", "auto_reply"})


def _split_results(value: str) -> list[str]:
    """Parte un ``Authentication-Results`` por ``;``.

    Descarta los comentarios (anidables) y vacía las cadenas entre comillas:
    ambos pueden contener texto elegido por el remitente, como
    ``"x;dmarc=pass"@dominio``.
    """
    segments: list[str] = []
    current: list[str] = []
    depth = 0
    quoted = False
    escaped = False
    for char in value:
        if escaped:
            escaped = False
        elif char == "\\" and (quoted or depth):
            escaped = True
        elif quoted:
            if char == '"':
                quoted = False
                current.append('"')
        elif char == "(":
            depth += 1
            current.append(" ")
        elif depth:
            if char == ")":
                depth -= 1
        elif char == '"':
            quoted = True
            current.append('"')
        elif char == ";":
            segments.append("".join(current))
            current = []
        else:
            current.append(char)
    segments.append("".join(current))
    return segments


def _authserv_pattern(authserv_id: str) -> re.Pattern[str]:
    """``*`` vale por parte de una etiqueta: nunca cruza un punto.

    Hace falta porque Hostinger firma con el nombre del servidor que recibió
    cada mensaje (``de-fra-smtpin4.hostinger.io``, ``fr-int-smtpin39...``).
    """
    parts = authserv_id.strip().lower().split("*")
    return re.compile("[a-z0-9-]*".join(re.escape(part) for part in parts))


def _authserv_pattern(authserv_id: str) -> re.Pattern[str]:
    """``*`` vale por parte de una etiqueta: nunca cruza un punto.

    Hace falta porque Hostinger firma con el nombre del servidor que recibió
    cada mensaje (``de-fra-smtpin4.hostinger.io``, ``fr-int-smtpin39...``).
    """
    parts = authserv_id.strip().lower().split("*")
    return re.compile("[a-z0-9-]*".join(re.escape(part) for part in parts))


def parse_authentication(
    msg: EmailHeaders, authserv_id: str | None
) -> dict[str, str | None] | None:
    """Resultados SPF/DKIM/DMARC según NUESTRO servidor de entrada.

    Solo cuenta el ``Authentication-Results`` de más arriba cuyo authserv-id sea
    el configurado; los de cualquier otro se ignoran porque el remitente puede
    escribirlos. Sin authserv-id configurado devuelve ``None``.
    """
    if not authserv_id:
        return None
    result: dict[str, str | None] = {"spf": None, "dkim": None, "dmarc": None}
    expected = _authserv_pattern(authserv_id)

    for value in msg.get_all("Authentication-Results", []):
        head, *rest = _split_results(str(value))
        tokens = head.split()  # authserv-id [versión]
        if not tokens or not expected.fullmatch(tokens[0].lower()):
            continue
        for segment in rest:
            match = _METHOD_RE.match(segment)
            if not match:
                continue
            method, outcome = match.group(1).lower(), match.group(2).lower()
            if outcome not in _RESULTS:
                continue
            # Con varias firmas DKIM alcanza con que una verifique.
            if result[method] is None or outcome == "pass":
                result[method] = outcome
        break

    return result


def is_auto_submitted(msg: EmailHeaders) -> bool:
    """Indica si el mensaje fue generado automáticamente (RFC 3834 y usos comunes)."""
    auto = msg.get("Auto-Submitted")
    if auto is not None:
        keyword = _split_results(str(auto))[0].strip().lower()
        if keyword != "no":
            return True
    if str(msg.get("Precedence") or "").strip().lower() in _BULK_PRECEDENCE:
        return True
    return "X-Autoreply" in msg or "X-Autorespond" in msg
