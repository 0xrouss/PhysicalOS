# Consola de PhysicalOS

La consola es la página que sirve el servidor en `/`. Está pensada para proyectarse en la demo (1920×1080 o 1280×720, leída a varios metros): modo oscuro, texto grande, nombres en inglés y una sola pantalla sin scroll de página; cada columna desplaza su propio contenido. Por debajo de 1100 px pasa a una columna. No usa CDN ni dependencias externas. El HTML no contiene datos; todo llega por `/api/operator/*` con el token de operador, que se guarda solo en la memoria de la pestaña.

## Arranque

```sh
uv run physical-os init      # una vez: tokens locales en .env
uv run physical-os           # sirve MCP, dispositivos y consola en http://127.0.0.1:8000/
uv run physical-os token     # token de operador para la pantalla de acceso
```

Sin hardware, un solo comando arranca el servidor real, el simulador y la consola con la sesión iniciada:

```sh
uv run python -m adapters.seeed_arm.sdk_setup   # una vez, para el brazo
uv run physical-os demo                         # --port 8001, --meshcat, --no-browser
```

Simula dos PineaCam, un StickS3 y el reBot B601-DM del adaptador `adapters/seeed_arm` (modelo cinemático DM, 13 capacidades). El navegador se abre en `/#login=<código>`: la página cambia ese código de un solo uso, válido dos minutos, por el token y lo borra de la barra de direcciones. Con `--no-browser`, o con `uv run python -m adapters.sim`, inicia sesión con el archivo `operator-token` que imprime la terminal. En esa terminal, `plug pinecone-02` reproduce la animación de plug and play y `unplug pinecone-01` la desconexión.

## Vista principal

La vista por defecto es la cara de la demo: cabecera con el logo, una frase de estado en lenguaje humano y la fila fija **Devices · Capabilities · MCP tools 4**; debajo, el mensaje de plug and play y los nombres de las cuatro herramientas. **Body** muestra solo hardware real (la pantalla de operador `operator-ui` y el StickS3 de voz por USB, que no se registra como dispositivo, se tratan aparte: el primero solo en Details, el segundo como tarjeta de micrófono). Las acciones no disponibles quedan atenuadas con el motivo al pasar el ratón. Los fallos se muestran como una frase corta y un consejo («The camera is not responding. Unplug it and plug it back in.»); el código y el mensaje técnicos solo en Details. **Activity** agrupa los reinicios en una línea, no repite uniones, oculta las de la pantalla de operador y descarta «not recognised» de hardware que discovery identificó después. La misión, el reto de tres vistas y la calibración del brazo son herramientas de operador y viven en Details. Una sesión de consola o de acciones rápidas que solo pausó un reinicio se reanuda sola con la siguiente acción manual; una misión con nombre sigue pausada hasta que alguien la reanude.

## Modo detalle

Por defecto no se ven datos técnicos: ids de dispositivo, épocas, VID:PID, nombres `*.v1`, latencias, la marca `declared`, el bloque de transportes ni el JSON de argumentos y resultados. La tecla `D` o el botón **Details** de la cabecera los muestran; la preferencia se recuerda en ese navegador. La cabecera indica una sola vez si el perfil es `Simulation` o `Hardware`.

Bajo la cabecera, una fila fija muestra **Devices**, **Capabilities** y **MCP tools** (este último sale de `mcp_tools` en `/api/operator/state`, el mismo catálogo que devuelve `tools/list`). Al enchufar algo, los dos primeros suben y se resaltan con `+N`; MCP tools marca `unchanged`, porque cada dispositivo añade inventario, no herramientas.

**Modo presentación** para proyector o vídeo: botón **Present**, tecla `P` o `?stage=1` (`?stage=0` lo quita sin tocar la preferencia guardada). Agranda la letra, pone las cifras y las cuatro herramientas en grande, oculta los paneles vacíos (vistas del reto sin verificar, reglas vacías, transportes) para que Live y la voz ocupen su sitio, muestra cada paso de voz como acción legible con su resultado, y deja la tarjeta del dispositivo recién enchufado 60 s con todas sus acciones.

## Qué muestra

- **Body:** un panel por dispositivo registrado, con nombre legible, transporte (o «Last seen» si está offline), recursos ocupados y todas sus capacidades; la época y los datos escalares de `metadata` y `properties` van al modo detalle. Los botones se generan desde `physical_list`: un dispositivo nuevo, incluido uno aprendido con `learn-unknown-device`, aparece con sus capacidades declaradas sin cambiar la consola. En modo detalle, las capacidades declaradas por el dispositivo llevan la marca `declared`.
- **Plug and play:** cuando discovery informa de una conexión, aparece una banda grande con las etapas *Connected → Identified → Adapter deployed → Registered → Capabilities live*; la etapa siguiente se anima mientras llega y, al terminar, se listan las capacidades nuevas por su nombre. Un dispositivo desconocido aparece con borde discontinuo (el ámbar queda reservado para `Simulation`); al desenchufar, la banda se marca en rojo y el panel del dispositivo pasa a offline tras el timeout de heartbeat.
- **Result:** el último resultado. Las capturas muestran la vista y el marcador ArUco verificado; `vision.detect.v1` dibuja las cajas sobre la foto analizada y `vision.ocr.v1` los polígonos y el texto. Si la inferencia se hizo sobre un frame en vivo que no se subió, se dibuja sobre un lienzo del mismo tamaño y se indica.
- **Brazo:** modelo cinemático del URDF oficial del B601-DM (Seeed-Projects/reBot-DevArm, commit `b62b027`) movido por el último estado articular conocido. Se arrastra para orbitar. El estado sale de resultados `joints[{joint_id, position_rad}]`, `joints_rad[6]` + `gripper_rad`, o `{joint_id, position_rad}` de un movimiento, y de `properties.joints` en el heartbeat si un adaptador lo publica. El heartbeat tiene prioridad, así que el modelo se anima en directo mientras el brazo se mueve. El líder (IDs 0–6) se desplaza un índice. Los ángulos se dibujan como radianes nominales del URDF; el cero de un encoder real puede diferir. El panel lateral agrupa un control por cada capacidad `arm.*` declarada, con parámetros tomados de su esquema: *Safety* (`STOP`, `Read joints`, `Where is the tool?`), *Gestures* (un botón con nombre por cada valor del `enum` de `arm.gesture.v1`; si `properties.gestures` trae `[{name, label}]`, se usa esa etiqueta), *Teach* (`arm.record.v1` con formulario, un botón por gesto de `properties.recorded` en `arm.replay.v1` y la calibración de `arm.gesture_calibrate.v1`), *Gripper* (abrir, cerrar, 50 %), *Nudge tool* (seis direcciones, 1 cm), *Named pose* (las poses que enumera el esquema), *Wrist and joints* (±10° de muñeca, ±5° por eje) y *Targets* (home, y formularios para `move_to`, `move_joints` y `move_pose` rellenados con la última posición conocida, y `pick` con el objetivo de `properties.target`). Las filas de articulaciones se actualizan en su sitio; los botones solo se rehacen si cambian las capacidades, su salud o la época, para que un clic no caiga sobre un nodo sustituido.
- **Actions:** operaciones recientes con hora, quién la pidió (`agent`, `voice`, `operator`, `system`), dispositivo, resumen de parámetros y resultado, estado y latencia, intercaladas con eventos clave (dispositivo que entra o sale, vista aceptada, nota del agente, respuesta humana). Un clic lleva la operación al spotlight.
- **Voice:** eventos `voice.transcription` (lo oído), `voice.decision`/`voice.action` (pasos, en una línea pequeña) y `voice.response` (respuesta del agente) del journal. El último turno se muestra a tamaño grande y los anteriores se atenúan. Si existe `GET /api/operator/voice-events`, la consola también lo consulta. Cada turno indica su origen (StickS3, Console o Mac). Debajo, *Talk to the body* envía texto o una grabación del micro al puente de voz por `POST /api/operator/voice-input`; ver [voz desde la consola](../../../adapters/voice/README.md#desde-la-consola-sin-sticks3). Sin `localhost` ni HTTPS el navegador no deja grabar: la consola oculta el micro y deja el texto.
- **Aprobación (§10.4):** la pestaña actúa como el dispositivo `operator-ui`. Un prompt del agente o la aprobación de la misión aparece abajo con botones grandes; la respuesta usa la ruta de interacción del §10. `Request approval` deja elegir la pantalla (operator-ui o StickS3).

## Vista en directo

Una cámara que declara `vision.preview.v1` muestra el botón **● Live** en su tarjeta. Al pulsarlo, la consola pide la vista (60 s, renovada cada 50 s) y abre la pestaña **Live** del panel Result. Lee el último frame con `GET /api/operator/preview/<device_id>` (loopback y token del operador, como el resto de `/api/operator/`) unas ocho veces por segundo y muestra los fps reales. La casilla *Draw detected objects* lanza `vision.detect.v1` sobre el frame cada 4 s y dibuja las cajas encima. **■ Stop live** deja de leer y la cámara se detiene sola a los pocos segundos.

## Acciones manuales

Cada capacidad lista abre un formulario generado desde su `input_schema` (enum, números con rango, texto, booleanos, vectores fijos o JSON). Las capacidades integradas tienen formularios propios: foto libre por defecto para `vision.capture.v1` (elegir una vista añade `verify_view: true` y comprueba su marcador; pulsar un panel Front/Side/Back pendiente abre ese formulario), fuente (frame en vivo o foto guardada de la misión) para detección y OCR, texto y opciones para la pantalla. Si no hay misión abierta, la primera acción abre una "Operator console session" con el modo del perfil del servidor. Cuando OpenClaw llama a `mission.create`, el servidor cancela esa sesión de consola con motivo `superseded_by_agent` y crea la del agente; las acciones manuales posteriores se suman a la misión del agente. Una misión creada por el agente nunca se sustituye: un segundo `mission.create` devuelve `MISSION_BUSY` con su `mission_id`. Un `capability.invoke` sin `mission_id` se une a la misión abierta o abre una misión de acciones rápidas, que también cede ante el siguiente `mission.create`.

El aviso inferior (notificaciones y prompts) solo captura el puntero en su tarjeta: la franja degradada deja pasar los clics a la página. Un aviso se cierra al pulsarlo; un prompt permanece hasta que se responde o el servidor lo retira.

## Transportes

| Etiqueta | Significado |
| --- | --- |
| `USB network` | PineaCam por su enlace de red USB (`enX`). Camino por defecto. |
| `USB` / `USB serial` | Periférico USB del Mac (reBot, cámara de muñeca) o despliegue por puerto serie (StickS3). |
| `Wi-Fi` | Dispositivo encontrado por discovery por Wi-Fi. |
| `Wi-Fi/LAN link` | El dispositivo se registró desde una IP de la LAN (StickS3 siempre envía su HTTP por Wi-Fi). |
| `Local adapter` | El adaptador corre en este Mac. |
| `Browser` | Esta pestaña como `operator-ui`. |

La red del evento, MUSZ_Guest, aísla a los clientes entre sí: un dispositivo en ella no alcanza el puerto 8000 del Mac. Usa USB para PineaCam y el brazo. El StickS3 y cualquier PineaCam por Wi-Fi necesitan una red propia sin aislamiento (hotspot del móvil o router de viaje) con el Mac en la misma red. Para comprobarlo allí, conecta el Mac y el dispositivo a la red y prueba `ping <IP del dispositivo>` desde el Mac; si no responde con ambos conectados, la red aísla clientes.

## Contratos para otros componentes

- **Discovery** envía `POST /api/discovery/report` en cada etapa (solo loopback, sin token, solo informativo).
- **Voz:** guarda cada evento como `store.event("voice.transcription" | "voice.decision" | "voice.action" | "voice.response", turn_id=..., text=..., language=..., details=...)`. Las llamadas MCP disparadas por voz usan `idempotency_key` con prefijo `voice:` para que la consola las atribuya a `voice`.
- **Brazo:** cualquier capacidad `arm.*` aparece sola. Para animar el modelo, devuelve posiciones con alguno de los formatos de la sección Brazo, o publícalas en `properties.joints` del heartbeat. Un heartbeat que solo cambia `properties` se registra como `capability.properties_changed`, que la consola no muestra en el registro de acciones.

## Marca

Fondo `#141416` de la marca con grises neutros, un solo acento verde `#5EE6A0` (la cara superior del cubo: en línea, hecho, OpenClaw y acción principal), rojo para fallos y desconexiones, y ámbar sólo para `Simulation`. Tipografía Inter, con JetBrains Mono para ids, horas y datos técnicos; las dos van en `fonts/` (OFL 1.1, subconjunto latino) para que la consola se vea igual sin red. La cabecera y el login usan el logo oficial en variante oscura (`brand/physicalos-logo-dark.svg`) y el favicon del cubo, copiados de [`docs/brand`](../../../docs/brand/README.md).
