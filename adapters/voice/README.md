# Voz de PhysicalOS

El Mac recibe audio del M5StickS3 por serie USB, transcribe con Whisper y envía el texto al agente. El agente consulta las capacidades de PhysicalOS por MCP. El Mac sintetiza la respuesta con `say` y envía un WAV mono de 16 kHz al altavoz del Stick. El firmware muestra el texto conforme llega. La cadena de audio reutiliza la captura, el preprocesamiento y el modelo multilingüe del puente del workshop de StickOS (`sticks3-lab`, commit `81c9c5a`, `bridge/README.md`). El firmware usa las APIs de audio de [UIFlow2](https://uiflow-micropython.readthedocs.io/en/2.4.8/hardware/speaker.html).

## Ensayo en el Mac

Instala `ffmpeg` y `whisper.cpp` y coloca el modelo multilingüe `ggml-small.bin` en `~/.cache/whisper/` o pasa `--model`. Se reutiliza el modelo local del workshop si ya existe. Comprueba que `say -v '?'` lista Paulina y Samantha.

```sh
uv sync --locked
uv run python -m adapters.sim
```

En otra terminal, usa el directorio «Voice --token-dir» que imprime el simulador.

```sh
SIM_DIR=/ruta/impresa/por/el/simulador
uv run python -m adapters.voice --token-dir "$SIM_DIR" --agent offline --text 'Haz una foto con la cámara'
uv run python -m adapters.voice --token-dir "$SIM_DIR" --agent offline --text 'What do you see?'
uv run python -m adapters.voice --token-dir "$SIM_DIR" --agent offline --mic --seconds 4
```

Autoriza el micrófono en macOS para la terminal que lanza `ffmpeg`. También puedes usar `--wav archivo.wav`, `--language es|en` para fijar el idioma y `--url` para cambiar el puerto. `--agent offline` usa los comandos fijos de la demo con los proveedores simulados anunciados en MCP. `--mic`, `--wav` y `--text` reproducen la respuesta en el Mac.

El backend predeterminado usa un agente OpenClaw. Configura el MCP del agente según [README §16.3](../../README.md#163-configuración-en-openclaw), apuntando la URL y el token del agente al mismo servidor que el puente. Comprueba `openclaw mcp doctor physical_os --probe`. Lanza el puente con `--openclaw-agent <id>` y quita `--agent offline`. El puente llama a `openclaw agent` por Gateway, o usa el runtime local con `--openclaw-local`. Las preguntas de inventario consultan `physical_list` en el puente y se responden con una sola frase, incluso si el agente remoto no interviene. [Referencia de OpenClaw](https://docs.openclaw.ai/cli/agent).

Si necesitas un agente LLM independiente, usa `--agent llm` con `VOICE_LLM_BASE_URL`, `VOICE_LLM_MODEL` y `VOICE_LLM_API_KEY` en un `.env` local. El endpoint debe servir Chat Completions con salida de objeto JSON. El modelo selecciona un proveedor del inventario y el puente invoca la operación con el MCP de PhysicalOS.

Las acciones abren una misión para cada turno y la cierran al terminar, con claves de idempotencia por turno. Usa una instancia de ensayo sin otra misión activa. Para la cámara, «¿qué ves?» usa las detecciones declaradas y «haz una foto» espera la captura. El brazo físico necesita un proveedor configurado que anuncie movimiento relativo y apertura de pinza. Los comandos de voz utilizan las capacidades anunciadas por el adaptador y sus límites.

## Prueba con el StickS3

Con el puente cerrado, carga **sólo** el script de voz por USB. Cambia el puerto por el que enumere el Stick.

```sh
PORT=/dev/cu.usbmodem101
(
  mkdir /tmp/sticks3-usb.lock || exit 1
  trap 'rmdir /tmp/sticks3-usb.lock' EXIT
  uv run --with mpremote mpremote connect "$PORT" resume cp \
    firmware/m5_stick_s3/src/physicalos_voice.py :/flash/physicalos_voice.py
)
uv run --with pyserial python -m adapters.voice --token-dir "$SIM_DIR" --agent offline --usb "$PORT"
```

Mantén **A** (GPIO11), di «haz una foto con la cámara» y suelta. Comprueba que la pantalla muestra «Simulación: Foto capturada», que el Stick reproduce esa frase, y que la operación `vision.capture.v1` llega a `succeeded` en el servidor. Anota el `operation_id` y los tiempos. Repite manteniendo A y pulsando **B** (GPIO12) antes de soltar para verificar cancelación. B cancela la grabación o la respuesta y solicita cancelar el turno. Una orden ya entregada a un dispositivo puede terminar igualmente.

Para una foto física, arranca PhysicalOS con perfil físico, una cámara física registrada y OpenClaw configurado con ese MCP. Quita `--token-dir`, usa los tokens de operador y MCP de tu `.env` local y añade `--profile physical`. Pronuncia la misma frase y confirma el JPEG físico en `physical_status` del ID de operación. USB serie funciona con el aislamiento de clientes de MUSZ_Guest. La voz usa USB y no necesita las credenciales Wi-Fi de la cámara. El upload conserva firmware, ajustes de arranque y las otras apps.

## Contrato de eventos para la UI

`POST /api/operator/voice-events` acepta JSON con `turn_id` (UUID), `type`, `language` (`es` o `en`), `text` (1–700 caracteres) y `details` (objeto opcional). Devuelve `201` con `event_id`. Los tipos son:

| Tipo | Contenido |
| --- | --- |
| `voice.transcription` | Texto reconocido y origen de la entrada. |
| `voice.decision` | Capacidad escogida o consulta de inventario, con el backend. |
| `voice.action` | Operación MCP aceptada con `details.operation_id`, `capability`, `device_id`, `arguments` y estado observado. |
| `voice.response` | Respuesta hablada o cancelación y los tiempos de preparación disponibles en milisegundos. |

`GET /api/operator/voice-events?after_event_id=0` devuelve `{events,next_event_id,has_more}`, hasta 100 eventos ordenados. Cada elemento tiene los campos de escritura, más `event_id` y `created_at` (UTC). Usa `next_event_id` como cursor y vuelve a pedir inmediatamente si `has_more` es verdadero. Agrupa por `turn_id`. El feed se guarda junto a los eventos de operación de PhysicalOS. Los dos métodos requieren loopback y `Authorization: Bearer <token de operador>`.

`ready_ms` mide del PCM recibido o texto ingresado hasta el WAV listo. El Mac imprime `playback_complete_ms` tras `afplay`. La transferencia USB y la latencia acústica del Stick se miden con la prueba física.

### Recorrido medido en el Mac

Audio de entrada generado localmente para hacer repetible el ensayo, Whisper multilingüe, dispositivos de `adapters.sim`, agente `offline` y salida de audio reproducida por el Mac.

```text
Transcripción: Haz una foto con la cámara.
Decisión: vision.capture.v1
Acción: pinecone-01, target_view=front, op_f5a0cb43fa6f418886040eac944b343d
Respuesta: Simulación: Foto capturada.
Whisper 311 ms | agente y MCP 129 ms | TTS 662 ms
WAV listo 1104 ms | reproducción terminada 3711 ms
```
