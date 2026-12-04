# Skills de OpenClaw

| Skill | Qué hace | Cómo se usa |
| --- | --- | --- |
| [`physical-os`](physical-os/SKILL.md) | Enseña al agente a usar el cuerpo físico por el MCP de PhysicalOS: listar dispositivos y capacidades, abrir la misión en el modo correcto, ejecutar y seguir operaciones, pedir guía o aprobación humana y reaccionar a altas y desconexiones. | El modelo la carga sola cuando la tarea toca hardware. También se invoca con `/physical-os <petición>`. |
| [`learn-unknown-device`](learn-unknown-device/SKILL.md) | Convierte un informe de discovery de un USB desconocido en manifiesto, adaptador y autoprueba, con aprobación humana antes de escribir en el dispositivo. | Sólo manual: `/learn-unknown-device discovery/.state/unknown/<informe>.json`. Para serie por líneas, `python -m discovery.learn` y `physical-os demo --unknown-device` ([README](learn-unknown-device/README.md#dispositivo-serie-por-líneas-en-directo)). |

Las dos usan el formato `SKILL.md` de OpenClaw 2026.12.x: carpeta con frontmatter YAML (`name`, `description` y claves opcionales) e instrucciones en Markdown. `physical-os` declara `metadata.openclaw.requires.config: ["mcp.servers.physical_os"]`, así que sólo aparece como lista cuando OpenClaw tiene configurado el servidor MCP del [§16.3](../README.md#163-configuración-openclaw).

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

MiniCPM5-15B-A2.5B por ModelBest rechazó el prompt de sistema por defecto de OpenClaw (`content_policy_violation`), con y sin skills. Por eso la voz usa su propio prompt (`adapters/voice/openclaw-voice-prompt`) y las skills se demuestran en una sesión normal de OpenClaw con otro modelo.
