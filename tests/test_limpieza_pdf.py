"""Tests unitarios puros para la limpieza de encabezados y pies repetidos en PDF."""

from app.services.limpieza_pdf import (
    MAX_LARGO_LINEA_REPETIDA,
    MIN_PAGINAS_LIMPIEZA,
    PROPORCION_MINIMA_PAGINAS,
    limpiar_repetidos,
    normalizar_linea_layout,
)


def test_constantes_del_modulo() -> None:
    assert PROPORCION_MINIMA_PAGINAS == 0.7
    assert MIN_PAGINAS_LIMPIEZA == 3
    assert MAX_LARGO_LINEA_REPETIDA == 120


def test_normalizar_linea_layout() -> None:
    assert (
        normalizar_linea_layout("  Manual de Usuario · Versión 3.0 · 17/11/2026  ")
        == "manual de usuario · versión #.# · #/#/#"
    )
    assert normalizar_linea_layout("   ") == ""


def test_cinco_paginas_con_pie_y_numero_en_cuatro_se_borran_en_esas_cuatro() -> None:
    pie = "Manual técnico · versión 2.0 · 01/05/2026"
    paginas = [
        ("Portada del documento", ["Portada del documento"]),
        (f"Contenido página dos. {pie} 1 / 4", ["Contenido página dos.", pie, "1 / 4"]),
        (f"Contenido página tres. {pie} 2 / 4", ["Contenido página tres.", pie, "2 / 4"]),
        (f"Contenido página cuatro. {pie} 3 / 4", ["Contenido página cuatro.", pie, "3 / 4"]),
        (f"Contenido página cinco. {pie} 4 / 4", ["Contenido página cinco.", pie, "4 / 4"]),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos == [
        "Portada del documento",
        "Contenido página dos.",
        "Contenido página tres.",
        "Contenido página cuatro.",
        "Contenido página cinco.",
    ]
    assert resultado.paginas_totales == 5
    assert resultado.paginas_limpiadas == 4
    assert resultado.lineas_repetidas == 1
    assert resultado.numero_pagina is True


def test_rotulo_en_tres_de_cinco_paginas_se_queda() -> None:
    rotulo = "Paso a paso"
    paginas = [
        (f"{rotulo} Iniciar sesión en el portal.", [rotulo, "Iniciar sesión en el portal."]),
        (f"{rotulo} Cargar un formulario nuevo.", [rotulo, "Cargar un formulario nuevo."]),
        (f"{rotulo} Confirmar el envío.", [rotulo, "Confirmar el envío."]),
        ("Glosario de términos.", ["Glosario de términos."]),
        ("Preguntas frecuentes.", ["Preguntas frecuentes."]),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos == [
        "Paso a paso Iniciar sesión en el portal.",
        "Paso a paso Cargar un formulario nuevo.",
        "Paso a paso Confirmar el envío.",
        "Glosario de términos.",
        "Preguntas frecuentes.",
    ]
    assert resultado.paginas_limpiadas == 0
    assert resultado.lineas_repetidas == 0
    assert resultado.numero_pagina is False


def test_pdf_de_dos_paginas_no_limpia_nada() -> None:
    pie = "Documento interno · versión 1.0"
    paginas = [
        (f"Primera página. {pie} 1 / 2", ["Primera página.", pie, "1 / 2"]),
        (f"Segunda página. {pie} 2 / 2", ["Segunda página.", pie, "2 / 2"]),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos == [
        f"Primera página. {pie} 1 / 2",
        f"Segunda página. {pie} 2 / 2",
    ]
    assert resultado.paginas_limpiadas == 0
    assert resultado.lineas_repetidas == 0
    assert resultado.numero_pagina is False


def test_numero_de_pagina_en_el_medio_del_texto_plano_se_borra() -> None:
    paginas = [
        (
            "Encabezado inicial 1 / 12 Sección uno: apertura del trámite.",
            ["Encabezado inicial", "Sección uno: apertura del trámite.", "1 / 12"],
        ),
        (
            "Encabezado dos 2 / 12 Sección dos: carga de adjuntos.",
            ["Encabezado dos", "Sección dos: carga de adjuntos.", "2 / 12"],
        ),
        (
            "Encabezado tres 3 / 12 Sección tres: cierre del trámite.",
            ["Encabezado tres", "Sección tres: cierre del trámite.", "3 / 12"],
        ),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos == [
        "Encabezado inicial Sección uno: apertura del trámite.",
        "Encabezado dos Sección dos: carga de adjuntos.",
        "Encabezado tres Sección tres: cierre del trámite.",
    ]
    assert resultado.paginas_limpiadas == 3
    assert resultado.numero_pagina is True


def test_fraccion_del_contenido_con_otro_denominador_se_queda() -> None:
    paginas = [
        ("Completaste 3 / 5 pasos obligatorios. 1 / 17", ["Completaste 3 / 5 pasos obligatorios.", "1 / 17"]),
        ("Solo falta validar el comprobante. 2 / 17", ["Solo falta validar el comprobante.", "2 / 17"]),
        ("Resumen final de la carga. 3 / 17", ["Resumen final de la carga.", "3 / 17"]),
        ("Anexo de códigos. 4 / 17", ["Anexo de códigos.", "4 / 17"]),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos[0] == "Completaste 3 / 5 pasos obligatorios."
    assert resultado.textos[1] == "Solo falta validar el comprobante."
    assert resultado.paginas_limpiadas == 4
    assert resultado.numero_pagina is True


def test_fraccion_con_mismo_denominador_duplicada_en_pagina_solo_borra_primera() -> None:
    """Limitación conocida: `count=1` elimina solo la primera aparición con ese denominador."""
    paginas = [
        ("Avance 2 / 10 del módulo. Pie 1 / 10", ["Avance 2 / 10 del módulo.", "1 / 10"]),
        ("Detalle del segundo módulo. 2 / 10", ["Detalle del segundo módulo.", "2 / 10"]),
        ("Detalle del tercer módulo. 3 / 10", ["Detalle del tercer módulo.", "3 / 10"]),
        ("Detalle del cuarto módulo. 4 / 10", ["Detalle del cuarto módulo.", "4 / 10"]),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos[0] == "Avance del módulo. Pie 1 / 10"
    assert resultado.textos[1] == "Detalle del segundo módulo."
    assert resultado.paginas_limpiadas == 4


def test_pie_con_version_o_fecha_variable_se_borra_igual() -> None:
    paginas = [
        (
            "Texto página uno. Guía operativa · versión 3.0 · 10/11/2026",
            ["Texto página uno.", "Guía operativa · versión 3.0 · 10/11/2026"],
        ),
        (
            "Texto página dos. Guía operativa · versión 3.1 · 12/11/2026",
            ["Texto página dos.", "Guía operativa · versión 3.1 · 12/11/2026"],
        ),
        (
            "Texto página tres. Guía operativa · versión 3.2 · 15/11/2026",
            ["Texto página tres.", "Guía operativa · versión 3.2 · 15/11/2026"],
        ),
        (
            "Texto página cuatro. Guía operativa · versión 4.0 · 20/12/2026",
            ["Texto página cuatro.", "Guía operativa · versión 4.0 · 20/12/2026"],
        ),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos == [
        "Texto página uno.",
        "Texto página dos.",
        "Texto página tres.",
        "Texto página cuatro.",
    ]
    assert resultado.paginas_limpiadas == 4
    assert resultado.lineas_repetidas == 1


def test_pagina_que_queda_vacia_se_descarta_y_conserva_numeracion() -> None:
    pie = "Manual genérico · revisión 1"
    paginas = [
        (f"Introducción general. {pie}", ["Introducción general.", pie]),
        (f"{pie}", [pie]),
        (f"Cierre del documento. {pie}", ["Cierre del documento.", pie]),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.paginas == [
        (1, "Introducción general."),
        (3, "Cierre del documento."),
    ]
    assert resultado.textos == ["Introducción general.", "Cierre del documento."]
    assert resultado.paginas_limpiadas == 3


def test_lineas_largas_repetidas_no_se_borran() -> None:
    linea_larga = "Aviso legal corporativo repetido: " + ("cláusula estándar " * 6).strip()
    assert len(normalizar_linea_layout(linea_larga)) > MAX_LARGO_LINEA_REPETIDA

    paginas = [
        (f"Capítulo uno. {linea_larga}", ["Capítulo uno.", linea_larga]),
        (f"Capítulo dos. {linea_larga}", ["Capítulo dos.", linea_larga]),
        (f"Capítulo tres. {linea_larga}", ["Capítulo tres.", linea_larga]),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos == [
        f"Capítulo uno. {linea_larga}",
        f"Capítulo dos. {linea_larga}",
        f"Capítulo tres. {linea_larga}",
    ]
    assert resultado.paginas_limpiadas == 0
    assert resultado.lineas_repetidas == 0


def test_generico_pie_y_encabezado_de_otra_empresa_se_borran_ambos() -> None:
    """Caso genérico independiente de cualquier cliente puntual."""
    encabezado = "Informe anual 2026"
    paginas = [
        (
            "Portada ejecutiva. Empresa X · Confidencial · Página 1 de 12",
            ["Portada ejecutiva.", "Empresa X · Confidencial · Página 1 de 12"],
        ),
        (
            f"{encabezado} Resumen financiero del primer trimestre. Empresa X · Confidencial · Página 2 de 12",
            [encabezado, "Resumen financiero del primer trimestre.", "Empresa X · Confidencial · Página 2 de 12"],
        ),
        (
            f"{encabezado} Evolución operativa regional. Empresa X · Confidencial · Página 3 de 12",
            [encabezado, "Evolución operativa regional.", "Empresa X · Confidencial · Página 3 de 12"],
        ),
        (
            f"{encabezado} Indicadores de calidad de servicio. Empresa X · Confidencial · Página 4 de 12",
            [encabezado, "Indicadores de calidad de servicio.", "Empresa X · Confidencial · Página 4 de 12"],
        ),
        (
            f"{encabezado} Perspectivas para el año próximo. Empresa X · Confidencial · Página 5 de 12",
            [encabezado, "Perspectivas para el año próximo.", "Empresa X · Confidencial · Página 5 de 12"],
        ),
    ]

    resultado = limpiar_repetidos(paginas)

    assert resultado.textos == [
        "Portada ejecutiva.",
        "Resumen financiero del primer trimestre.",
        "Evolución operativa regional.",
        "Indicadores de calidad de servicio.",
        "Perspectivas para el año próximo.",
    ]
    assert resultado.paginas_totales == 5
    assert resultado.paginas_limpiadas == 5
    assert resultado.lineas_repetidas == 2
    assert resultado.numero_pagina is False
