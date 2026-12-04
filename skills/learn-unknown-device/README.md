# Aprender un dispositivo USB en OpenClaw

Si el checkout de PhysicalOS es el workspace del agente, OpenClaw carga la skill desde `<workspace>/skills`. Para otro workspace, añade la ruta absoluta de `PhysicalOS/skills` a la lista existente `skills.load.extraDirs` de `~/.openclaw/openclaw.json`.

```json5
{
  skills: {
    load: { extraDirs: ["/ruta/PhysicalOS/skills"] }
  }
}
```

Conserva las demás entradas de la configuración. Abre una sesión con acceso al checkout del host que ejecuta discovery, permiso de lectura para el informe y acceso a las herramientas MCP de PhysicalOS del §16.3 del README raíz. Comprueba la instalación con `openclaw skills info learn-unknown-device` e invoca `/learn-unknown-device discovery/.state/unknown/<informe>.json` desde esa sesión. La invocación manual mantiene el flujo asociado a un informe elegido por el operador. [Skills](https://docs.openclaw.ai/tools/skills) · [Configuración de skills](https://docs.openclaw.ai/tools/skills-config)

## Ensayo sin USB

Desde la raíz:

```sh
uv sync --locked --group dev
uv run pytest -q tests/test_learn_unknown_device.py
```

El ensayo lee el informe simulado, compara sus descriptores con el manifiesto, valida una trama serie del fixture y registra el sensor en la aplicación real con un token efímero. Comprueba que el heartbeat mantiene el sensor online y que el servidor lo marca como simulado. El catálogo del núcleo no tiene una capacidad de temperatura, por lo que el ejemplo registra una lista vacía. El manifiesto de ejemplo queda junto al adaptador como artefacto de ensayo. Los pasos de activación de una familia revisada están en la [guía de discovery](../../discovery/README.md#lanzar-una-familia-nueva).
