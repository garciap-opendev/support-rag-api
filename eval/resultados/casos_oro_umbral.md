# Casos de oro funcionales — Baseline por umbral

- **Fecha:** 2026-12-14
- **Modelo:** `intfloat/multilingual-e5-small`
- **k:** `5`
- **Umbral:** `0.865`

| Categoría | Casos | PASS | FAIL | % PASS |
| --- | ---: | ---: | ---: | ---: |
| `respondible` | 76 | 43 | 33 | 56.6% |
| `fuera_de_tema` | 7 | 7 | 0 | 100.0% |
| `pedido_accion` | 11 | 7 | 4 | 63.6% |
| `requiere_humano` | 22 | 14 | 8 | 63.6% |
| `sin_sentido` | 8 | 8 | 0 | 100.0% |
| `mezclada_no_respondible` | 6 | 5 | 1 | 83.3% |
| `mezclada_con_ruido` | 6 | 1 | 5 | 16.7% |
| `repo_md` | 6 | 6 | 0 | 100.0% |
| **Total** | **142** | **91** | **51** | **64.1%** |
