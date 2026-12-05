# OpenClaw skills for PhysicalOS

PhysicalOS gives OpenClaw a body over MCP, built from whatever you plug in. These two skills are how the agent uses that body and how it grows it.

| Skill | What it does | Why it matters |
| --- | --- | --- |
| [`physical-os`](physical-os/SKILL.md): **Use the body** | Lists what the body can do, picks the right capability, runs it, checks its status and says what it did. It asks a person to approve when the task needs it, and keeps going when a device is unplugged. | OpenClaw needs no device-specific code. A camera, a screen or an arm is a list of capabilities the device declares, so the same agent works with whatever is plugged in today. |
| [`learn-unknown-device`](learn-unknown-device/SKILL.md): **Grow the body** | Probes a USB device PhysicalOS has never seen, writes down its capabilities from its datasheet, tests them live and registers it, with no new code. It asks a person before anything that writes to the device. | The body is not limited to the hardware we planned for. A new device becomes new capabilities for OpenClaw during the demo. |

**How to use them.** OpenClaw loads `physical-os` on its own when a task needs hardware; you can also call `/physical-os <request>`. `learn-unknown-device` runs only when the operator calls it: `/learn-unknown-device discovery/.state/unknown/<report>.json`. For line-based serial devices there is a faster path with `python -m discovery.learn` and `physical-os demo --unknown-device` ([details, in Spanish](learn-unknown-device/README.md#dispositivo-serie-por-líneas-en-directo)).

Both follow the OpenClaw 2026.12.x `SKILL.md` format: a folder with YAML frontmatter (`name`, `description` and optional keys) and Markdown instructions. `physical-os` declares `metadata.openclaw.requires.config: ["mcp.servers.physical_os"]`, so it shows as ready only when OpenClaw has the PhysicalOS MCP server configured ([§16.3](../README.md#163-configuración-openclaw)).

Any hardware. One body.

---

*Detalles de instalación, prueba y perfil MiniCPM5, en español:*

## Instalación

Desde la raíz del repo, con `openclaw` 2026.12.x en el PATH y el perfil de OpenClaw que vayas a usar:

```sh
openclaw skills install ./skills/physical-os
openclaw skills install ./skills/learn-unknown-device
openclaw skills info physical-os
openclaw skills info learn-unknown-device
```

`install` copia cada carpeta al directorio `skills/` del workspace activo. Para actualizar tras un cambio, repite el comando con `--force`. Para el directorio compartido de todos los agentes, añade `--global`. Si el Gateway está en marcha, reinícialo o abre una sesión nueva (`/new`) para que el agente reciba la lista actualizada.

Alternativa sin copiar: añade la ruta absoluta de `PhysicalOS/skills` a `skills.load.extraDirs` de `openclaw.json`.

Si tu configuración restringe herramientas con `tools.allow` (por ejemplo `["physical_os__*"]`), añade `skills_search` y `skills_read`. Sin ellas, algunos runtimes (como el harness de Codex) no pueden leer el cuerpo de la skill y el agente actúa sin sus reglas. Si usas `agents.defaults.skills` como allowlist, incluye `physical-os` y `learn-unknown-device`.

## Prueba

Comprobación de carga (OpenClaw 2026.12.2, perfil aislado con el MCP `physical_os` configurado):

```text
$ openclaw skills info physical-os
physical-os ✓ Ready
  Source: openclaw-workspace
  Visible to model: yes
  Available as command: yes
Requirements:
  Config: ✓ mcp.servers.physical_os

$ openclaw skills info learn-unknown-device
learn-unknown-device ✓ Ready
  Source: openclaw-workspace
  Visible to model: no
  Available as command: yes
```

`learn-unknown-device` queda fuera del prompt a propósito (`disable-model-invocation: true`): sólo se ejecuta cuando el operador la invoca con un informe concreto.

Turno real con `uv run physical-os demo --port 8010 --no-browser` como cuerpo simulado, el plugin Codex y GPT‑6.2‑Astra:

```sh
openclaw mcp doctor physical_os --probe     # - physical_os: ok
openclaw agent --local -m "/physical-os Haz una foto de la cara frontal con la cámara y dime el resultado y el operation_id en dos frases."
```

El agente llamó a `skills_read(physical-os)`, `physical_list`, `mission.create` con `mode: simulation`, `capability.invoke` de `vision.capture.v1` en `pinecone-01` y `physical_status` hasta `succeeded`. Respondió: «La cámara simulada capturó la cara frontal y el sistema validó la imagen al detectar el marcador 10». Con una misión ya abierta, la misma petición devolvió `MISSION_BUSY` y el agente pidió el ID de la misión en lugar de crear otra.

## Con MiniCPM5 de ModelBest (accesible desde China)

`skills/openclaw.modelbest.json` es el perfil de OpenClaw para usar las dos skills con MiniCPM5-15B-A2.5B, sin OpenAI. Cárgalo en un directorio de estado propio, distinto del de la voz: dos `openclaw agent --local` sobre el mismo estado se bloquean por la base SQLite.

```sh
export OPENCLAW_STATE_DIR="$HOME/.cache/physicalos-openclaw-skills"
export PHYSICAL_OS_OPENCLAW_COMPAT_PLUGIN="$PWD/skills/openclaw-modelbest-compat"
export PHYSICAL_OS_MCP_URL=http://127.0.0.1:8000/mcp PHYSICAL_OS_MCP_TOKEN=...   # el de la demo o de .env
mkdir -p "$OPENCLAW_STATE_DIR" && cp skills/openclaw.modelbest.json "$OPENCLAW_STATE_DIR/openclaw.json"
export OPENCLAW_CONFIG_PATH="$OPENCLAW_STATE_DIR/openclaw.json"
openclaw skills install ./skills/physical-os && openclaw skills install ./skills/learn-unknown-device
uv run --env-file .env openclaw agent --local --agent main -m "/physical-os Haz una foto de la cara frontal y dime el operation_id."
```

Qué resuelve el perfil:

- **`content_policy_violation`.** ModelBest rechaza la petición entera cuando el prompt de sistema de OpenClaw incluye la línea de seguridad de credenciales «Permission blocks: … preferring scoped access over disabling safeguards. Never invent settings or bypass restrictions.». El plugin `openclaw-modelbest-compat` quita sólo esas líneas en el hook `before_model_request` de las peticiones a `modelbest`. El resto del prompt, las skills y el MCP no cambian.
- **Ventana de contexto.** ModelBest anuncia 512k tokens para MiniCPM5. Con los 32k del perfil de voz y las herramientas por defecto, OpenClaw cortaba el turno con `context_overflow` antes de enviarlo. El perfil declara 131072.
- **Razonamiento.** Con razonamiento, MiniCPM5 a veces gasta los tokens de salida sin responder (`incomplete_turn`) y un turno tarda 64–124 s. El perfil envía `chat_template_kwargs.enable_thinking=false` por `params.extra_body`.
- **Herramientas.** Con las 65 herramientas por defecto, el modelo usaba `nodes` o `presence` para «¿qué dispositivos tengo?». `tools.allow` deja las de PhysicalOS, las de skills y las de archivos y terminal que necesita `learn-unknown-device`.
- **Visión.** El perfil incluye MiniCPM-V-4.7-35B-A3B, con imagen y herramientas. Úsalo con `--model modelbest/MiniCPM-V-4.7-35B-A3B` cuando el agente deba mirar la foto con `include_images`.

El servidor también ayuda a modelos pequeños. Un `capability.invoke` sin `mission_id` se une a la misión abierta o abre una misión de acciones rápidas que cualquier `mission.create` posterior sustituye. Si una acción lleva campos de otra, el error lista los campos válidos. `MISSION_BUSY` incluye el `mission_id` abierto.

Ensayo del 5 de diciembre con `uv run physical-os demo` y este perfil (OpenClaw 2026.12.2, MiniCPM5 sin razonamiento salvo donde se indica):

| Petición | Resultado | Tiempo |
| --- | --- | ---: |
| `/physical-os` foto frontal y `operation_id` | Foto capturada, marcador 10, `operation_id` devuelto (4 de 4) | 53–97 s |
| `/physical-os` mover el brazo 1 cm | `arm.nudge.v1` `succeeded` (2 de 2) | 24–32 s |
| `/physical-os` abrir la pinza | `arm.gripper.v1` aceptado en un intento; el otro agotó los 3 min | 1 de 2 |
| `/physical-os` foto y descripción, MiniCPM-V 4.7 | «La foto frontal muestra un marcador ArUco negro sobre un fondo blanco» | 54 s |
| `/learn-unknown-device` con `examples/unknown-sensor.json`, sólo identificación | Identificó el sensor de temperatura serie simulado y propuso una capacidad | 20 s |
| Igual con razonamiento | Foto correcta | 64–124 s |

Los turnos fallidos fueron bucles del modelo con argumentos de otra acción o una misión en el modo equivocado; los arreglos del servidor de arriba los redujeron. Para la demo en directo, la voz con el Gateway caliente es la ruta fiable (5–12 s por orden). Enseñad las skills con peticiones de un solo paso y con margen de tiempo.
