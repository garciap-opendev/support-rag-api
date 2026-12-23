"""Funciones puras para limpiar y formatear el historial de conversación."""

from collections.abc import Mapping, Sequence
import re

MAX_HISTORIAL_MENSAJES = 20

_CITA_EN_TEXTO_REGEX = re.compile(r"[ \t]*\[\d+(?:\s*,\s*\d+)*\]")
_ESPACIOS_MULTIPLES_REGEX = re.compile(r"[ \t]{2,}")


def quitar_citas(texto: str) -> str:
    """Elimina citas `[n]` y `[n, m]` de una respuesta previa del asistente."""
    sin_citas = _CITA_EN_TEXTO_REGEX.sub("", texto)
    sin_citas = _ESPACIOS_MULTIPLES_REGEX.sub(" ", sin_citas)
    return "\n".join(linea.strip() for linea in sin_citas.splitlines()).strip()


def limpiar_historial(
    mensajes: Sequence[Mapping[str, str]],
    *,
    max_mensajes: int = MAX_HISTORIAL_MENSAJES,
) -> list[dict[str, str]]:
    """Conserva hasta los últimos `max_mensajes`, quita citas en `assistant` y evita iniciar con `assistant`."""
    if max_mensajes <= 0 or not mensajes:
        return []

    limpios: list[dict[str, str]] = []
    for item in mensajes:
        role = item["role"]
        content = item["content"]
        texto = quitar_citas(content) if role == "assistant" else content.strip()
        if not texto:
            continue
        limpios.append({"role": role, "content": texto})

    recortados = limpios[-max_mensajes:]
    while recortados and recortados[0]["role"] == "assistant":
        recortados = recortados[1:]

    return recortados


def armar_mensaje_reescritura(
    mensaje: str, historial: Sequence[Mapping[str, str]]
) -> str:
    """Construye el mensaje `user` con `<conversacion>` y `<mensaje>` para `POST /reescribir`."""
    lineas = [
        f"{'Usuario' if item['role'] == 'user' else 'Asistente'}: {item['content']}"
        for item in historial
    ]
    conversacion = "\n".join(lineas)
    return (
        f"<conversacion>\n{conversacion}\n</conversacion>\n\n"
        f"<mensaje>\n{mensaje}\n</mensaje>"
    )
