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

Autoriza el micrófono en macOS para la terminal que lanza `ffmpeg`. También puedes usar `--wav archivo.wav`, `--language es|en|zh` para fijar el idioma (por defecto `auto`: contesta en el idioma de quien habla, con la voz de `say` de ese idioma) y `--url` para cambiar el puerto. `--agent offline` usa los comandos fijos de la demo con los proveedores simulados anunciados en MCP. `--mic`, `--wav` y `--text` reproducen la respuesta en el Mac.

### OpenClaw con ModelBest

El perfil de la demo usa OpenClaw 2026.12.2 con MiniCPM5-15B-A2.5B. Guarda `MODELBEST_API_KEY` en el `.env` local. Desde la raíz del repo, con `openclaw` en el PATH y el simulador de arriba activo:

```sh
export OPENCLAW_CONFIG_PATH="$PWD/adapters/voice/openclaw.modelbest.json"
export OPENCLAW_STATE_DIR="$HOME/.cache/physicalos-openclaw-voice"
export PHYSICAL_OS_OPENCLAW_PROMPT_PLUGIN="$PWD/adapters/voice/openclaw-voice-prompt"
export PHYSICAL_OS_MCP_URL=http://127.0.0.1:8000/mcp
export PHYSICAL_OS_MCP_TOKEN="$(cat "$SIM_DIR/mcp-token")"
uv run --env-file .env openclaw mcp doctor physical_os --probe
uv run --env-file .env python -m adapters.voice --token-dir "$SIM_DIR" --openclaw-local \
  --language es --wav orden.wav --reply-wav respuesta.wav
```

El perfil aísla el estado de la demo y carga un prompt dedicado al equipo. OpenClaw consulta el inventario real y decide e invoca la capacidad MCP. El puente comprueba el estado devuelto por PhysicalOS antes de anunciar el resultado. `--reply-wav` guarda la voz sintetizada en silencio. Omítelo para reproducirla en el Mac.

Para usar GPT-6 Luna como principal y MiniCPM5 como reserva, inicia sesión en OpenClaw con la suscripción de ChatGPT y usa `{"primary":"openai/gpt-6-luna","fallbacks":["modelbest/MiniCPM5-15B-A2.5B"]}` en `agents.defaults.model` de tu copia del perfil. Ambos usan el prompt compacto. OpenClaw se encarga del cambio de proveedor.

El perfil sube `maxTokens` a 2048: con 1024, MiniCPM5 a veces gastaba la salida en razonamiento y el turno terminaba sin respuesta. Apagar el razonamiento empeora la voz: el modelo dejó de llamar a la herramienta en inventario, foto y «¿qué ves?». Las intenciones del prompt caliente llevan frases de ejemplo; sin ellas «¿qué ves?» hacía una foto en lugar de `vision.detect.v1`. Ensayo de la madrugada del 5 de diciembre, dos rondas de las cinco órdenes del guion con el Gateway caliente: 10 de 10 acciones correctas, acuse a los 0,65–0,69 s y respuesta útil a los 5,5–11,8 s. ModelBest respondió más lento que en la primera medición.

### Cualquier capacidad declarada

El prompt inicial de OpenClaw se mantiene del mismo tamaño al conectar más dispositivos. El puente consulta el catálogo por MCP y, cuando reconoce un gesto u otra orden, puede pasar una sola llamada resuelta con sus argumentos y época de conexión. Para una capacidad que el puente no reconoce, OpenClaw empieza con `physical_list(detail="summary")` y consulta el contrato del proveedor con `physical_list(device_id=..., detail="full")` si lo necesita. También puede filtrar por capacidad. Las consultas explícitas de inventario muestran el hardware disponible en ese momento. Las operaciones de grabación, reproducción, calibración y movimiento absoluto del brazo quedan fuera del catálogo de voz.

«Haz una foto» y «¿qué ves?» se resuelven en el puente contra el inventario actual. «¿Qué ves?» llama a `vision.describe.v1`, que usa MiniCPM-V para describir la imagen. Si OpenClaw termina sin actuar ante otra orden clara que coincide con el catálogo, el puente ejecuta la llamada y registra `backend: catalog` y `details.fallback: openclaw_no_action`. Si el modelo omite una consulta de inventario o su respuesta, el puente consulta y responde directamente. «Para» cancela la vigilancia y pide al brazo que pare si está disponible.

Ensayo del 5 de diciembre con el brazo DM simulado y el Gateway caliente. Las 16 órdenes ejecutaron la capacidad y los argumentos correctos, con la respuesta lista en 0,8–8,2 s:

- «¿Qué hardware tengo?», «¿qué ves?» y «haz una foto».
- «Mueve el brazo a la izquierda», «sube el brazo» y «baja el brazo».
- «Abre la pinza» y «cierra la pinza».
- «Vuelve a la posición inicial», «¿dónde está la herramienta?» y «para el brazo».
- Los gestos «asiente», «niega con la cabeza», «saluda», «señala la cámara» y «coge la pieza».

OpenClaw eligió 13 llamadas; la red del catálogo completó 2 («abre la pinza» y «sube el brazo») y el STOP fue directo.

### Plan B sin modelo

Con `--agent openclaw`, el puente cambia solo a un agente local cuando OpenClaw no puede responder. Antes de cada turno comprueba por TCP el `baseUrl` del proveedor del perfil de OpenClaw (1,5 s). Si no responde, si el Gateway no arranca o no tiene `MODELBEST_API_KEY`, o si no hay una acción en 15 s con `--openclaw-warm` (35 s por turno local), cancela la misión del turno y repite la orden con el plan B. Después de un fallo, omite OpenClaw durante 30 s.

`--fallback auto` usa el LLM local de `--agent llm` cuando `VOICE_LLM_BASE_URL` y `VOICE_LLM_MODEL` están configurados y, si no, los comandos fijos de la demo: foto, «¿qué ves?», mover a la izquierda, abrir la pinza e inventario. La respuesta empieza por «Modo local», el feed de la UI muestra el backend de la decisión y `details.fallback` el motivo. `--fallback none` desactiva el cambio y `--openclaw-timeout` ajusta la espera. Un rechazo de PhysicalOS, como `MISSION_BUSY`, no activa el plan B.

| Fallo ensayado | Antes | Con plan B |
| --- | --- | --- |
| Proveedor inalcanzable, turno local | 52,1 s y «No pude completar la solicitud» | 2,7 s, foto capturada |
| Proveedor que acepta la conexión y no responde, Gateway caliente | 48 s | 16,2 s |
| Gateway sin `MODELBEST_API_KEY` | «No pude confirmar una acción» | 2,1 s |
| Gateway parado | El puente terminaba con un error | 2,7 s |

### Demo con Gateway caliente

Con las variables de arriba en las dos terminales, arranca el Gateway antes de la demo. Usa una copia del perfil en el directorio de estado para que los archivos de mantenimiento de OpenClaw queden allí.

```sh
mkdir -p "$OPENCLAW_STATE_DIR"
cp adapters/voice/openclaw.modelbest.json "$OPENCLAW_STATE_DIR/openclaw.json"
export OPENCLAW_CONFIG_PATH="$OPENCLAW_STATE_DIR/openclaw.json"
export OPENCLAW_GATEWAY_PORT=18793
uv run --env-file .env openclaw gateway run --allow-unconfigured --bind loopback --port 18793
```

En la terminal del puente, apunta a la misma copia de configuración y usa `--openclaw-warm` en lugar de `--openclaw-local`. Para ensayar varias grabaciones con una sola conexión:

```sh
mkdir -p /tmp/physicalos-respuestas
uv run --env-file .env python -m adapters.voice --token-dir "$SIM_DIR" --openclaw-warm \
  --language es --wav inventario.aiff --wav foto.aiff --wav izquierda.aiff --wav pinza.aiff \
  --reply-wav /tmp/physicalos-respuestas
```

El puente conserva una conexión ACP con OpenClaw y refresca su catálogo MCP cada diez segundos. Cuando entrega una llamada resuelta a OpenClaw, incluye el ID y la época de conexión del proveedor elegido. Se oye «Vale, un momento» mientras se ejecuta el turno. El puente sintetiza la respuesta cuando confirma la consulta o la operación por MCP.

| Orden | Antes, primer WAV listo | Después, acuse listo | Después, respuesta útil lista | Llamadas de herramienta después |
| --- | ---: | ---: | ---: | ---: |
| ¿Qué hardware tengo? | 10,74 s | 0,91 s | 5,45 s | 0 |
| Haz una foto | 15,81 s | 0,93 s | 5,11 s | 1 |
| Mueve el brazo a la izquierda | 13,31 s | 0,93 s | 4,86 s | 1 |
| Abre la pinza | 18,83 s | 0,93 s | 5,83 s | 1 |

Mediciones desde el fin del audio de entrada. El acuse es la primera voz. Con salida real por `afplay`, el Mac inició el audio a los 0,93 s en inventario y 0,94 s en foto. En esa segunda tirada, la respuesta útil de foto estuvo lista a los 6,98 s. Los tiempos de red e inferencia varían. El altavoz del StickS3 queda por medir.

| Tramo de «haz una foto» | OpenClaw local por turno | Gateway caliente |
| --- | ---: | ---: |
| Whisper Small | 257 ms | 268 ms |
| Preparación hasta la primera petición al modelo | 4,70 s desde la creación de misión | 0,20 s, incluidos 33 ms de sesión ACP |
| Peticiones al modelo | 3, con tramos de 3,44 / 5,15 / 1,32 s | 2, con tramos de 5,68 / 1,02 s |
| Llamadas a herramientas | Inventario y ejecución | Ejecución |
| Acción, de aceptada a confirmada | 120 ms | 157 ms |
| TTS de la respuesta | 724 ms | 656 ms |

El Gateway se preparó en ~6 s y la conexión ACP en ~1,1 s, una vez antes de hablar. MiniCPM5-2B omitió las herramientas en el primer ensayo y necesitó cuatro llamadas de herramienta para el desplazamiento con el prompt acotado. Whisper Base ahorró cerca de 0,1 s en varias órdenes y transcribió mal el inventario y la orden de pinza. La demo conserva MiniCPM5-15B-A2.5B y Whisper Small.

Para los comandos del brazo, registra en el mismo servidor un [reBot en simulación cinemática](../seeed_arm/README.md#simulación) que anuncie `arm.nudge.v1` y `arm.gripper.v1`. Para usar otro agente existente, sigue la [configuración MCP](../../README.md#163-configuración-openclaw) y pasa `--openclaw-agent <id>`. El Gateway se usa cuando se omite `--openclaw-local`. [Referencia de OpenClaw](https://docs.openclaw.ai/cli/agent).

El agente LLM independiente usa `--agent llm` con `VOICE_LLM_BASE_URL` y `VOICE_LLM_MODEL`. Para un proveedor remoto, guarda también `VOICE_LLM_API_KEY` en el `.env` local. El endpoint debe servir Chat Completions con salida JSON (`json_schema` en loopback, `json_object` en remoto). La petición inicial contiene instrucciones fijas y la transcripción. Cuando el modelo devuelve `lookup`, el puente consulta `physical_list` y le pasa el resumen o el contrato filtrado. Para ejecutar la acción, el puente valida sus argumentos y elige un proveedor que la anuncie.

Para usar [Qwen2.5-1.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF) desde un GGUF local en el Mac, inicia `llama-server` en una terminal y el puente en otra.

```sh
llama-server -m /ruta/al/qwen2.5-1.5b-instruct-q4_k_m.gguf \
  --host 127.0.0.1 --port 18892 --alias physicalos-voice --ctx-size 8192 --parallel 1
```

```sh
VOICE_LLM_BASE_URL=http://127.0.0.1:18892/v1 VOICE_LLM_MODEL=physicalos-voice \
  uv run python -m adapters.voice --token-dir "$SIM_DIR" --agent llm --text 'Haz una foto con la cámara'
```

Las acciones abren una misión para cada turno y la cierran al terminar, con claves de idempotencia por turno. Usa una instancia de ensayo sin otra misión activa. Para la cámara, «¿qué ves?» usa las detecciones declaradas y «haz una foto» espera la captura. El brazo físico necesita un proveedor configurado que anuncie movimiento relativo y apertura de pinza. Los comandos de voz utilizan las capacidades anunciadas por el adaptador y sus límites.

### Reinicio de PhysicalOS con el puente en marcha

El puente mantiene la sesión MCP en una tarea propia. Si PhysicalOS se reinicia, la siguiente llamada recibe `Session not found`; el puente abre otra sesión y repite la llamada con la misma clave de idempotencia. Antes, cada turno fallaba hasta reiniciar el puente y, con `--usb`, el puente terminaba. Un turno que falla por cualquier motivo responde «No pude completar la solicitud» y el puente sigue escuchando. Con la demo simulada los tokens cambian en cada arranque, así que tras reiniciar `physical-os demo` hay que reiniciar también el puente.

## Desde la consola, sin StickS3

La caja *Talk to the body* del panel Voice manda texto (Enter) o una grabación del micro (mantener pulsado, o pulsar para empezar y otra vez para enviar) a `POST /api/operator/voice-input`, con el token de operador. El servidor sólo la encola; este puente la recoge con `GET /api/operator/voice-input/next` y la ejecuta con el mismo `Bridge.turn` que una frase del Stick: el audio del navegador (WebM/Opus o MP4/AAC) pasa por `ffmpeg` al PCM de 16 kHz del Stick y por el mismo Whisper, y luego OpenClaw o su plan B. Los eventos llevan `details.origin` (`stick`, `console` o `mac`) y la consola lo muestra junto a «Heard» o «Typed». La respuesta suena en el Mac con `say`; el Stick sólo reproduce la respuesta a su propio botón. *Sound off* la silencia. Los turnos del Stick y de la consola van de uno en uno.

```sh
uv run --env-file .env python -m adapters.voice --console --openclaw-warm   # sin Stick
uv run --env-file .env python -m adapters.voice --openclaw-warm --usb "$PORT"  # Stick y consola
```

Si ningún puente escucha, el servidor responde `503 VOICE_BRIDGE_OFFLINE` y la consola lo indica, en lugar de ejecutar la orden más tarde. Una orden que nadie recoge en 20 s se descarta. `physical-os demo` arranca su propio Gateway de OpenClaw (puerto libre, estado en `~/.cache/physicalos-openclaw-console-gateway`, log en `discovery/.state/console-gateway.log`) y este puente con `--console --openclaw-warm`. Un Gateway arrancado antes de la demo conoce un token MCP viejo, porque cambia en cada arranque; por eso la demo no lo reutiliza. Si el Gateway no arranca en 40 s, el puente usa OpenClaw por turno (`--openclaw-local`), y sin OpenClaw o sin `MODELBEST_API_KEY`, `--agent offline`. La consola acepta órdenes ~7 s después de lanzar la demo. Su log está en `discovery/.state/console-voice.log` y `--no-console-voice` lo desactiva. Con `--openclaw-warm`, el puente hace un turno de calentamiento antes de aceptar órdenes: sin él, el primer turno tardaba ~5 s más. El navegador sólo deja grabar en `localhost` o HTTPS; en otro origen la consola oculta el micro y deja el texto.

Ensayo del 5 de diciembre con `physical-os demo`, el brazo DM simulado, el Gateway caliente de la demo y la consola en Chrome (micro: MediaRecorder con un audio de prueba). Cinco turnos de cada tipo, todos decididos por OpenClaw (`arm.gesture.v1` `wave`):

| Entrada | En la consola («Typed»/«Heard») | Whisper | OpenClaw hasta la llamada | Gesto | Respuesta en la consola |
| --- | ---: | ---: | ---: | ---: | ---: |
| «wave at the judges» escrito | 0,10–0,16 s | — | 2,1–2,7 s | 4,3–4,5 s | 6,8–7,3 s |
| «Wave at the judges» por el micro | 0,51–0,56 s | 311–365 ms | 2,2–2,3 s | 4,3–4,4 s | 7,1–7,3 s |

Antes, con OpenClaw por turno, la respuesta llegaba a los 12–16 s. MiniCPM5 a veces añadía campos a la llamada (`"mode": "physical"`), PhysicalOS la rechazaba y el modelo la repetía, lo que sumaba ~3 s. Ahora, cuando la frase coincide con el catálogo, el prompt le da la llamada completa para copiarla tal cual. OpenClaw sigue decidiendo si la usa. Con el sonido activado, la respuesta escrita aparece cuando termina de sonar, unos 2 s después.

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

Añade `--mac-speaker` al comando del puente USB o configura `PHYSICAL_OS_VOICE_MAC_SPEAKER=1` para que las respuestas del Stick suenen en el Mac con `afplay`. La pantalla del Stick sigue mostrando el texto de la respuesta.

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

### Recorrido con OpenClaw y MiniCPM5

Cuatro grabaciones sintéticas en español pasaron por Whisper, OpenClaw 2026.12.2 con MiniCPM5-15B-A2.5B, MCP, los adaptadores simulados de cámara y reBot, y TTS del Mac. El tiempo hasta WAV se mide desde el audio de entrada ya grabado.

| Entrada | Llamada MCP observada | Respuesta | WAV listo | Duración de la voz |
| --- | --- | --- | ---: | ---: |
| ¿Qué hardware tengo? | `physical_list` | Tengo una cámara que captura y detecta, un brazo que mueve y agarra, y una pantalla que muestra y pregunta. | 10,74 s | 6,44 s |
| Haz una foto | `vision.capture.v1` en `pinecone-01` | Simulación: Foto capturada. | 15,81 s | 2,25 s |
| Mueve el brazo a la izquierda | `arm.nudge.v1` en `sim-rebot`, 1 cm | Simulación: Movimiento completado. | 13,31 s | 2,56 s |
| Abre la pinza | `arm.gripper.v1` en `sim-rebot`, `open` | Simulación: Acción de la pinza completada. | 18,83 s | 2,90 s |

Las tres operaciones terminaron en `succeeded` con claves `voice:` y los turnos quedaron en el feed de la UI. Las salidas son WAV mono de 16 kHz. El ensayo usa el prompt dedicado de la demo con las tres herramientas MCP expuestas directamente.

### Ensayos previos con agentes alternativos

Audio de entrada generado localmente para hacer repetible el ensayo, Whisper multilingüe, dispositivos de `adapters.sim`, agente `offline` y salida de audio reproducida por el Mac.

```text
Transcripción: Haz una foto con la cámara.
Decisión: vision.capture.v1
Acción: pinecone-01, target_view=front, op_f5a0cb43fa6f418886040eac944b343d
Respuesta: Simulación: Foto capturada.
Whisper 311 ms | agente y MCP 129 ms | TTS 662 ms
WAV listo 1104 ms | reproducción terminada 3711 ms
```

En un puerto serie virtual, el puente recibió PCM y devolvió un WAV válido de 2,25 s. Cancelar antes de `VEND` descartó la grabación y el siguiente comando completó la captura. Con el brazo simulado de la consola, «mueve el brazo a la izquierda» y «open the gripper» ejecutaron sendas operaciones MCP. El StickS3 y la latencia acústica siguen pendientes de conexión física.

Con Qwen local por `--agent llm`, la misma captura de audio completó `op_b3cf18183230407da9bcaeb31ee0590b` y respondió «Simulación: Foto capturada». Whisper tardó 324 ms, el agente y MCP 253 ms y TTS 710 ms. El WAV estuvo listo en 1.290 ms y `afplay` terminó en 4.385 ms. «What do you see?» ejecutó `vision.detect.v1` y devolvió «The simulated camera detects: person».

Con el [simulador cinemático del reBot](../seeed_arm/README.md#simulación), el LLM eligió `arm.nudge.v1` con `{"direction":"left","cm":1}` en español y `arm.gripper.v1` con `{"action":"open"}` en inglés. MCP confirmó ambas operaciones.

VoxCPM2 entregó el audio de «Simulación: foto capturada» en 863 ms, incluidos los fragmentos SSE. La voz del Mac tardó 666 ms para la misma frase. Whisper reconoció las dos muestras. La demo usa la voz local para evitar la latencia de red en la síntesis.

## Gestos del brazo

El modo sin conexión y las opciones del Gateway caliente incluyen los gestos que el brazo publica en `arm.gesture.v1`, con las frases de su catálogo. «Saluda», «señala la cámara», «coge la pieza» y «déjala en la caja» eligen `wave`, `point_camera`, `pick_front` y `place_box`. Con OpenClaw y MiniCPM5 en el simulador, el modelo tardó 3,4–7,2 s hasta la llamada y el gesto empezó unos 0,4 s después de la orden MCP. [Biblioteca y calibración](../seeed_arm/README.md#gestos-con-nombre)

## Conversación e idioma

Las frases que no piden una acción física no abren misión: saludos, gracias, «¿me oyes?» o preguntas sobre PhysicalOS y OpenClaw reciben una respuesta corta de OpenClaw (sin herramientas) en el idioma de quien habla; «¿qué puedes hacer?» resume el inventario vivo. Sin modelo, el plan B contesta con frases fijas. «No pude confirmar una acción del dispositivo» queda solo para órdenes que no llegaron a ejecutarse, y un fallo del dispositivo dice qué capacidad falló y por qué.

El idioma sale de Whisper (audio) o del propio texto (consola): español, inglés o chino, con las voces `Paulina`, `Samantha` y `Tingting` de `say`. Con `--language es` Whisper queda fijado en español; para contestar en el idioma de cada frase deja el valor por defecto (`auto`).

Una pregunta de detección hace una sola llamada: en cuanto la primera operación termina bien, el puente corta el turno del modelo y resume los objetos que vio («Veo una botella», o «No veo objetos claros»). «Haz una foto y dime qué ves» hace la foto y después la detección, como llamadas directas del catálogo.

### Memoria de la conversación

Los turnos del StickS3 y de la consola comparten una conversación: el puente guarda los últimos 8 turnos (lo que dijo el operador, la respuesta y cada acción con su capacidad, dispositivo, objetos vistos, texto leído e ID de evidencia) y pone un resumen compacto en el prompt de OpenClaw. Cada turno sigue usando su propia sesión del Gateway y su propia misión: el prompt de un turno lleva su `mission_id` y su clave de idempotencia, y una sesión reutilizada los repetiría en el siguiente.

El puente resuelve él mismo las referencias y le da a OpenClaw la llamada exacta, igual que con las frases del catálogo:

- «Ejecuta la última (o la primera) acción que has dicho»: la capacidad que nombró la última respuesta que enumeraba opciones. Si necesita un dato (dirección, gesto, mensaje), OpenClaw lo pregunta.
- «Hazlo otra vez», «repite la foto», «la última acción»: repite la última acción (la última foto, si la frase dice foto).
- «Y ahora con la otra cámara»: la misma acción en otro dispositivo que la tenga; si no hay otro, lo dice sin llamar al modelo.
- «Detecta objetos (o lee el texto) en esa foto»: `vision.detect.v1` u `vision.ocr.v1` con `{"source":"evidence","evidence_id":…}` de la última foto. PhysicalOS acepta la evidencia de una misión anterior del mismo modo; una misión física nunca lee una foto simulada.
- «¿Qué has visto antes?», «¿qué has hecho?»: respuesta sin misión desde la conversación.

Si OpenClaw no hace la llamada, el catálogo la ejecuta; sin Internet, el plan B usa las mismas referencias y contesta «¿qué has visto antes?» con los últimos objetos. STOP no depende de la memoria. La conversación se reinicia con **New mission** en la consola o tras 10 minutos sin hablar. Cuando el puente ya conoce la llamada, el prompt lleva solo los 2 últimos turnos; con 6 turnos completos el modelo tardaba unos 70 ms más por turno guardado. En la demo con MiniCPM5 la diferencia medida fue de unos 0,2 s por turno.
