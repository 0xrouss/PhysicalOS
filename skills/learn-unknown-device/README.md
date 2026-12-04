# Aprender un dispositivo USB en OpenClaw

Instálala desde la raíz del repo con `openclaw skills install ./skills/learn-unknown-device` ([skills del repo](../README.md)). Si el checkout de PhysicalOS es el workspace del agente, OpenClaw carga la skill desde `<workspace>/skills`. Para otro workspace, añade la ruta absoluta de `PhysicalOS/skills` a la lista existente `skills.load.extraDirs` de `~/.openclaw/openclaw.json`.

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

El ensayo valida una trama serie simulada y registra `env.temperature.v1` con los esquemas del [manifiesto](examples/manifest.json). El adaptador publica el estado por heartbeat y devuelve la lectura por `/result`. Para verificar también la llamada MCP y el resultado marcado como simulado, ejecuta `uv run pytest -q tests/test_mcp_http.py -k device_declared`.

Para una familia nueva, declara el nombre versionado y una autoprueba en el manifiesto. Añade `input_schema` y `output_schema` de JSON Schema Draft 2020-12 si el nombre es nuevo. Autoriza el nombre en la credencial local del dispositivo y envía los esquemas durante el registro §10. Usa `physical_list` para descubrir el contrato y la época del proveedor, `physical_execute` para enviar los argumentos y `physical_status` para comprobar el resultado. La [guía de discovery](../../discovery/README.md#lanzar-una-familia-nueva) describe cómo activar la familia.

## Dispositivo serie por líneas en directo

Para hardware serie con un protocolo de texto documentado, la skill tiene un camino rápido: el modelo redacta el protocolo como datos ([`serial-line.md`](serial-line.md)) y `discovery/learn.py` lo valida, lo prueba contra el puerto con los comandos de sólo lectura y genera el manifiesto y el adaptador sobre `adapters/serial_line`. OpenClaw corre con el perfil [`openclaw/openclaw.json`](openclaw/openclaw.json): prompt propio (MiniCPM5 rechaza el prompt por defecto), sin herramientas y con el razonamiento de MiniCPM5 desactivado (`thinkingFormat: qwen-chat-template`), que deja cada borrador en unos 4–5 s de modelo. Si un borrador falla, los errores vuelven al modelo, hasta tres intentos.

```sh
uv run --env-file .env python -m discovery.learn discovery/.state/unknown/<informe>.json --datasheet <protocolo.md>
```

`physical-os demo --unknown-device` monta el recorrido completo con el AN-2 simulado de [`fixtures/tindra-an2`](../../fixtures/tindra-an2/DATASHEET.md) ([guion](../../DEMO.md#momento-estrella-hardware-desconocido)). Los tests `tests/test_unknown_device.py` lo cubren sin OpenClaw.

