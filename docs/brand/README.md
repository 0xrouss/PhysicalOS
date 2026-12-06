# Marca PhysicalOS

Logo oficial: el cubo y el nombre «PhysicalOS», con el texto ya vectorizado (Inter 500 + 700). No hace falta la fuente.

## Archivos

| Carpeta | Contenido |
| --- | --- |
| `svg/` | Originales. Úsalos siempre que se pueda. `physicalos-logo-*` es el logo completo, `physicalos-icon-*` solo el cubo y `physicalos-app-icon.svg` el icono de app sobre fondo oscuro. |
| `png/` | Logo oscuro y claro a 1200 px de ancho e icono de app a 512 px, con fondo transparente. |
| `pdf/` | Logo vectorial para imprenta y documentos. |
| `favicon/` | `favicon.svg`, `favicon.ico` (16, 32 y 48) y PNG a 16, 32, 48 y 192 px. |

## Qué variante usar

- **dark** sobre fondos oscuros, como la consola.
- **light** sobre fondos claros.
- **mono-white** y **mono-black** cuando solo hay una tinta.
- En Markdown de GitHub, usa `<picture>` con `prefers-color-scheme` para servir la variante oscura o la clara, como en el [README](../../README.md).

La consola sirve sus propias copias desde `src/physical_os/operator_assets/brand/`. Si cambia el logo, actualiza las dos.

## Colores

| Uso | Oscura | Clara |
| --- | --- | --- |
| Cara superior del cubo y «OS» | `#5EE6A0` | `#1FB06E` (cubo), `#12925C` («OS») |
| Cara izquierda | `#2FA36F` | `#14834F` |
| Cara derecha | `#1B6B48` | `#0B5234` |
| Texto | `#F5F5F5` sobre `#141416` | `#111113` |
