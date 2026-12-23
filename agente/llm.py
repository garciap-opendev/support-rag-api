"""Cliente de modelo de lenguaje: backends compatible con OpenAI (`/chat/completions`) y `fake`."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from fragmentos import Fragmento


@dataclass(frozen=True)
class RespuestaLLM:
    """Texto generado por el modelo y nombre del modelo utilizado."""

    texto: str
    modelo: str


class LLMRateLimitedError(Exception):
    """El proveedor devolvió HTTP 429 (límite de cuota o tasa)."""

    def __init__(self) -> None:
        super().__init__(
            "El proveedor de lenguaje rechazó la solicitud por límite de cuota."
        )
        self.tipo_causa = "HTTP429"


class LLMNoDisponibleError(Exception):
    """Fallo de comunicación, timeout o respuesta inválida del proveedor de LLM."""

    def __init__(self, tipo_causa: str = "LLMError") -> None:
        super().__init__("No se pudo obtener respuesta del proveedor de lenguaje.")
        self.tipo_causa = tipo_causa


class ClienteLLM(Protocol):
    """Contrato para solicitar una respuesta redactada a partir de prompt y fragmentos."""

    async def generar(
        self,
        system_prompt: str,
        user_message: str,
        historial: Sequence[Mapping[str, str]] | None = None,
    ) -> RespuestaLLM:
        """Envía los mensajes `system`, `historial` (opcional) y `user`, y devuelve la respuesta."""


def formatear_encabezado_fragmento(numero: int, fragmento: Fragmento) -> str:
    """Formatea la línea `[n] origen, página/sección X` con el mismo criterio de la UI."""
    tiene_pagina = fragmento.page_number is not None

    if fragmento.source and fragmento.source != "upload":
        if fragmento.repo and fragmento.path:
            origen = f"{fragmento.repo} · {fragmento.path}"
        elif fragmento.repo:
            origen = fragmento.repo
        elif fragmento.path:
            origen = fragmento.path
        else:
            origen = fragmento.filename

        if not tiene_pagina:
            return f"[{numero}] {origen}"

        es_pdf = (
            isinstance(fragmento.path, str)
            and fragmento.path.lower().endswith(".pdf")
        ) or fragmento.filename.lower().endswith(".pdf")
        etiqueta = "página" if es_pdf else "sección"
        return f"[{numero}] {origen}, {etiqueta} {fragmento.page_number}"

    origen = fragmento.filename
    if not tiene_pagina:
        return f"[{numero}] {origen}"

    es_md = fragmento.filename.lower().endswith(".md")
    etiqueta = "sección" if es_md else "página"
    return f"[{numero}] {origen}, {etiqueta} {fragmento.page_number}"


def armar_mensaje_usuario(pregunta: str, fragmentos: list[Fragmento]) -> str:
    """Construye el mensaje `user` con la pregunta del cliente y los fragmentos numerados."""
    bloques = [
        f"{formatear_encabezado_fragmento(indice, frag)}\n{frag.content}"
        for indice, frag in enumerate(fragmentos, start=1)
    ]
    cuerpo_fragmentos = "\n\n".join(bloques)
    return (
        f"Pregunta del cliente:\n{pregunta}\n\n"
        f"Fragmentos de la documentación:\n{cuerpo_fragmentos}"
    )


class ClienteLLMOpenAI:
    """Cliente HTTP para cualquier API compatible con `POST {LLM_BASE_URL}/chat/completions`."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        modelo: str,
        temperatura: float = 0.2,
        timeout_segundos: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._modelo = modelo
        self._temperatura = temperatura
        self._timeout_segundos = timeout_segundos
        self._transport = transport

    async def generar(
        self,
        system_prompt: str,
        user_message: str,
        historial: Sequence[Mapping[str, str]] | None = None,
    ) -> RespuestaLLM:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        mensajes: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt}
        ]
        if historial:
            mensajes.extend(
                {"role": item["role"], "content": item["content"]}
                for item in historial
            )
        mensajes.append({"role": "user", "content": user_message})

        payload = {
            "model": self._modelo,
            "temperature": self._temperatura,
            "messages": mensajes,
        }

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_segundos,
                transport=self._transport,
            ) as client:
                response = await client.post(self._url, headers=headers, json=payload)
        except Exception as exc:
            raise LLMNoDisponibleError(tipo_causa=type(exc).__name__) from None

        if response.status_code == 429:
            raise LLMRateLimitedError()
        if response.status_code != 200:
            raise LLMNoDisponibleError(tipo_causa=f"HTTP{response.status_code}")

        try:
            cuerpo = response.json()
            contenido = cuerpo["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMNoDisponibleError(tipo_causa="InvalidLLMResponse") from None

        if not isinstance(contenido, str) or not contenido.strip():
            raise LLMNoDisponibleError(tipo_causa="EmptyLLMResponse")

        return RespuestaLLM(texto=contenido.strip(), modelo=self._modelo)


class ClienteLLMFake:
    """Backend en memoria para pruebas automáticas sin tráfico de red."""

    def __init__(
        self,
        respuesta: str = "Según la documentación consultada [1], siga los pasos indicados.",
        modelo: str = "fake",
    ) -> None:
        self.respuesta = respuesta
        self.modelo = modelo
        self.llamadas: list[dict[str, Any]] = []

    async def generar(
        self,
        system_prompt: str,
        user_message: str,
        historial: Sequence[Mapping[str, str]] | None = None,
    ) -> RespuestaLLM:
        self.llamadas.append(
            {
                "system_prompt": system_prompt,
                "user_message": user_message,
                "historial": [
                    {"role": item["role"], "content": item["content"]}
                    for item in (historial or ())
                ],
            }
        )
        return RespuestaLLM(texto=self.respuesta, modelo=self.modelo)
