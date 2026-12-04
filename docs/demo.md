# Ensayo de PhysicalOS

El detector y sus fixtures los aporta la serie de Marc. El adaptador de PineaCam y el firmware StickS3 de Isma hablan con el mismo servidor. El perfil de simulación usa imágenes de fixture y expone sus proveedores con `simulated: true`. [Verificador](https://github.com/0xrouss/PhysicalOS/pull/13) · [PineaCam](https://github.com/0xrouss/PhysicalOS/pull/1) · [StickS3](https://github.com/0xrouss/PhysicalOS/pull/2)

## Arranque

Desde una copia que incluya el núcleo, el detector y los fixtures:

```bash
uv sync --locked --group dev
uv run physical-os init
uv run physical-os doctor
uv run pytest
```

Para una simulación con dos cámaras y un alta durante la misión, prepara los fixtures y deja el segundo proveedor fuera antes de arrancar:

```bash
uv run physical-os fixtures generate
uv run physical-os sim sim-m5-01 --offline --view side
uv run physical-os serve --profile simulation
```

Desde otra terminal del mismo directorio, `uv run physical-os sim sim-m5-01 --online` incorpora la cámara. Después de validar la lateral, `uv run physical-os sim sim-camera-01 --offline` deja caer la primera tras el umbral de presencia y `uv run physical-os sim sim-m5-01 --view back` cambia el encuadre simulado. La simulación presenta las interacciones. Para ensayar el clic, usa la interfaz de Marcos como `operator-ui`.

Para el ensayo físico, usa `uv run physical-os serve --profile physical --host 0.0.0.0`. Configura por USB o Wi-Fi la URL LAN del Mac y la identidad de cada adaptador. Las credenciales locales de `pinecone-01`, `m5-01` y `stick-01` provienen del archivo de dispositivos que generó `init`. El StickS3 presenta guías y recibe pulsaciones. La continuidad entre cámaras requiere la CoreS3-Lite u otra cámara física registrada.

## OpenClaw

Configura `physical_os` como servidor Streamable HTTP en `http://127.0.0.1:8000/mcp`, con el Bearer MCP disponible en el entorno del Gateway. Habilita `physical_list`, `physical_execute` y `physical_status` según §16.3 del README. Comprueba el transporte con `openclaw mcp doctor physical_os --probe` antes de arrancar el Gateway. Desde la sesión de OpenClaw, ejecuta `physical_list` para comprobar los proveedores. Si el Mac tiene un proxy HTTP, arranca el Gateway con `NO_PROXY=127.0.0.1,localhost,::1` para conservar la conexión local. El ensayo en el Mac usa OpenClaw 2026.12.2, el plugin Codex 2026.12.1 en modo de usuario local, GPT‑6.2‑Astra, Python 3.12.16 y MCP 2.3.0.

Pide documentar el objeto sin fijar de antemano qué cámara verá cada cara. Repite la frontal y confirma que se conserva `1/3`. Presenta la lateral a la segunda cámara y registra el momento en que el agente la reconoce. Retira la primera entre capturas y completa con la posterior. Solicita aprobación en la interfaz física o web y verifica `completed` tras la respuesta humana.

Para recuperar la misma misión después de reiniciar PhysicalOS, usa `physical_status` con su `mission_id`. Si está en `paused`, llama a `physical_execute` con `action: "mission.resume"`, el ID y una clave idempotente nueva. Comprueba las vistas guardadas y vuelve a pedir solo las pendientes con las épocas actuales. Una operación `unknown` sigue en el historial y el servidor conserva su incertidumbre.

## Gestos del brazo

El reBot ejecuta gestos con nombre por MCP, consola y voz. La calibración de la pieza y la caja en el venue y la checklist física de 10 minutos están en la [guía del brazo](../adapters/seeed_arm/README.md#gestos-con-nombre).

## Voz por USB

La [guía de voz](../adapters/voice/README.md) incluye el ensayo en el Mac, los comandos para cargar el script del StickS3 y el feed de transcripción, decisión, acción y respuesta que consume la UI.

## Datos para la entrega

Conserva el commit del núcleo, el de los componentes integrados y las versiones del día de la demo. Anota el ID de la misión física, los dispositivos que aportaron las tres vistas, el resultado del reinicio y la ficha en la interfaz de operador. Graba el vídeo de respaldo tras repetir el recorrido completo. Identifica cualquier grabación de fixtures como `SIMULATED`.
