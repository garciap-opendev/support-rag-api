"""Filtros deterministas para rechazar preguntas sin sentido o sin coincidencia léxica.

Funciones puras sin acceso a HTTP ni a base de datos. Nunca loguean la pregunta
ni el contenido de los fragmentos.
"""

from collections.abc import Sequence
import re
import unicodedata

PROPORCION_MAXIMA_BASURA: float = 0.5
MAX_CONSONANTES_SEGUIDAS: int = 4

_LARGO_MINIMO_PALABRA_LEXICA: int = 4
_LARGO_RAIZ_LEXICA: int = 5
_LARGO_MINIMO_NUMERO_LEXICO: int = 2
_LARGO_MINIMO_SIGLA: int = 2
_LARGO_MAXIMO_SIGLA_MAYUSCULAS: int = 5
_LARGO_MAXIMO_SIGLA_SIN_VOCALES: int = 4

_VOCALES: frozenset[str] = frozenset("aeiouáéíóúüy")
_VOCALES_ASCII: frozenset[str] = frozenset("aeiouy")

_PATRON_NUMERO_NEUTRO = re.compile(r"^\d+(?:[.,:/-]\d+)*$")
_PATRON_CODIGO = re.compile(r"^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+[-_]?\d+$")
_PATRON_SOLO_LETRAS = re.compile(r"^[a-záéíóúüñ]+$")
_PATRON_PALABRA_COMPUESTA = re.compile(r"^[a-záéíóúüñ]+(?:[-'’][a-záéíóúüñ]+)*$")
_PATRON_SEPARADOR_MILES = re.compile(r"(?<=\d)[.,](?=\d{3}(?!\d))")
_PATRON_TOKEN_LEXICO = re.compile(r"[A-Za-z0-9]+")
_PATRON_CODIGO_ALFANUMERICO = re.compile(r"^[a-z]+\d+$")

STOPWORDS: frozenset[str] = frozenset(
    {
        # Interrogativos y conectores
        "aunque",
        "como",
        "cual",
        "cuales",
        "cuando",
        "desde",
        "donde",
        "entre",
        "hasta",
        "mientras",
        "para",
        "pero",
        "porque",
        "quien",
        "quienes",
        "sino",
        "sobre",
        "tambien",
        # Demostrativos, pronombres y cuantificadores
        "algo",
        "algun",
        "alguna",
        "algunas",
        "algunos",
        "cada",
        "ellas",
        "ellos",
        "esas",
        "esos",
        "esta",
        "estas",
        "este",
        "esto",
        "estos",
        "misma",
        "mismo",
        "mucho",
        "nada",
        "otra",
        "otras",
        "otro",
        "otros",
        "siempre",
        "solo",
        "toda",
        "todas",
        "todo",
        "todos",
        "usted",
        "ustedes",
        # Verbos auxiliares y genéricos de consulta
        "debe",
        "deben",
        "debo",
        "estan",
        "estoy",
        "hacer",
        "hago",
        "necesito",
        "podes",
        "puede",
        "pueden",
        "puedo",
        "quiero",
        "saber",
        "tener",
        "tengo",
        "tiene",
        "tienen",
        # Saludos y cortesía
        "buenas",
        "buenos",
        "dias",
        "favor",
        "gracias",
        "hola",
        "noches",
        "saludos",
        "tardes",
    }
)


def _recortar_puntuacion_bordes(token: str) -> str:
    """Elimina signos de puntuación y símbolos unicode al inicio y al final del token."""
    inicio = 0
    fin = len(token)
    while inicio < fin and unicodedata.category(token[inicio])[0] in ("P", "S"):
        inicio += 1
    while fin > inicio and unicodedata.category(token[fin - 1])[0] in ("P", "S"):
        fin -= 1
    return token[inicio:fin]


def _max_consonantes_seguidas(texto_minusculas: str) -> int:
    """Devuelve la racha más larga de consonantes consecutivas (reinicia en separadores)."""
    maximo = 0
    actual = 0
    for ch in texto_minusculas:
        if ch in "-'’" or ch in _VOCALES:
            actual = 0
        else:
            actual += 1
            if actual > maximo:
                maximo = actual
    return maximo


def _clasificar_token(token: str) -> str:
    """Clasifica un token en vacio, neutro, sigla, palabra, codigo o basura."""
    limpio = _recortar_puntuacion_bordes(token)
    if not limpio:
        return "vacio"

    if _PATRON_NUMERO_NEUTRO.fullmatch(limpio):
        return "neutro"

    if _PATRON_CODIGO.fullmatch(limpio):
        return "codigo"

    minus = limpio.lower()
    if _PATRON_SOLO_LETRAS.fullmatch(minus):
        if len(minus) == 1:
            return "neutro"
        tiene_vocal = any(ch in _VOCALES for ch in minus)
        if not tiene_vocal:
            if _LARGO_MINIMO_SIGLA <= len(minus) <= _LARGO_MAXIMO_SIGLA_SIN_VOCALES:
                return "sigla"
            return "basura"
        if _max_consonantes_seguidas(minus) <= MAX_CONSONANTES_SEGUIDAS:
            return "palabra"
        return "basura"

    if _PATRON_PALABRA_COMPUESTA.fullmatch(minus):
        letras = minus.replace("-", "").replace("'", "").replace("’", "")
        if (
            len(letras) >= 2
            and any(ch in _VOCALES for ch in letras)
            and _max_consonantes_seguidas(minus) <= MAX_CONSONANTES_SEGUIDAS
        ):
            return "palabra"

    return "basura"


def es_pregunta_sin_sentido(pregunta: str) -> bool:
    """Devuelve True si la pregunta carece de texto reconocible o supera el umbral de basura."""
    normalizada = unicodedata.normalize("NFKC", pregunta)
    palabras = 0
    codigos = 0
    siglas = 0
    basura = 0

    for token in normalizada.split():
        clase = _clasificar_token(token)
        if clase == "palabra":
            palabras += 1
        elif clase == "codigo":
            codigos += 1
        elif clase == "sigla":
            siglas += 1
        elif clase == "basura":
            basura += 1

    if palabras + codigos + siglas == 0:
        return True

    denominador = palabras + codigos + basura
    if denominador == 0:
        return False

    return (basura / denominador) > PROPORCION_MAXIMA_BASURA


def _quitar_separadores_de_miles(texto: str) -> str:
    """Elimina punto o coma entre dígitos cuando le siguen exactamente 3 dígitos (`2.000` -> `2000`)."""
    return _PATRON_SEPARADOR_MILES.sub("", texto)


def _quitar_tildes(texto: str) -> str:
    """Descompone en NFKD y descarta marcas combinantes conservando mayúsculas/minúsculas."""
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(ch)
    )


def _extraer_terminos_pregunta(pregunta: str) -> tuple[set[str], set[str]]:
    """Extrae raíces (prefijo de 5) y términos exactos (números, códigos y siglas) de la pregunta."""
    preparada = _quitar_tildes(_quitar_separadores_de_miles(pregunta))
    raices: set[str] = set()
    exactos: set[str] = set()

    for token in _PATRON_TOKEN_LEXICO.findall(preparada):
        low = token.lower()
        if low.isdigit():
            if len(low) >= _LARGO_MINIMO_NUMERO_LEXICO:
                exactos.add(low)
        elif low.isalpha():
            es_sigla_mayus = (
                token.isupper()
                and _LARGO_MINIMO_SIGLA <= len(token) <= _LARGO_MAXIMO_SIGLA_MAYUSCULAS
                and low not in STOPWORDS
            )
            es_sigla_sin_vocales = (
                _LARGO_MINIMO_SIGLA <= len(low) <= _LARGO_MAXIMO_SIGLA_SIN_VOCALES
                and not any(ch in _VOCALES_ASCII for ch in low)
            )
            if es_sigla_mayus or es_sigla_sin_vocales:
                exactos.add(low)
            if len(low) >= _LARGO_MINIMO_PALABRA_LEXICA and low not in STOPWORDS:
                raices.add(low[:_LARGO_RAIZ_LEXICA])
        elif len(low) >= _LARGO_MINIMO_PALABRA_LEXICA or _PATRON_CODIGO_ALFANUMERICO.fullmatch(low):
            exactos.add(low)

    return raices, exactos


def hay_coincidencia_lexica(pregunta: str, fragmentos: Sequence[str]) -> bool:
    """Devuelve True si algún término relevante de la pregunta coincide en alguno de los fragmentos."""
    raices_pregunta, exactos_pregunta = _extraer_terminos_pregunta(pregunta)
    if not raices_pregunta and not exactos_pregunta:
        return False

    for fragmento in fragmentos:
        normalizado = _quitar_tildes(_quitar_separadores_de_miles(fragmento)).lower()
        for token in _PATRON_TOKEN_LEXICO.findall(normalizado):
            if token in exactos_pregunta:
                return True
            if (
                token.isalpha()
                and len(token) >= _LARGO_MINIMO_PALABRA_LEXICA
                and token[:_LARGO_RAIZ_LEXICA] in raices_pregunta
            ):
                return True

    return False
