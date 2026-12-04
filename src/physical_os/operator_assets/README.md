# Consola de PhysicalOS

La consola es la página que sirve el servidor en `/`. Está pensada para proyectarse en la demo: modo oscuro, texto grande y nombres en inglés. No usa CDN ni dependencias externas. El HTML no contiene datos; todo llega por `/api/operator/*` con el token de operador, que se guarda solo en la memoria de la pestaña.

## Arranque

```sh
uv run physical-os init      # una vez: tokens locales en .env
uv run physical-os           # sirve MCP, dispositivos y consola en http://127.0.0.1:8000/
uv run physical-os token     # token de operador para la pantalla de acceso
```

Sin hardware, `uv run python -m adapters.sim` arranca el servidor real con dos PineaCam, un StickS3 y un reBot B601-DM simulados. Imprime la URL de la consola y el archivo `operator-token`. En su terminal, `plug pinecone-02` reproduce la animación de plug and play y `unplug pinecone-01` la desconexión.

## Qué muestra

- **Body:** un panel por dispositivo registrado, con estado online/offline, época de conexión, transporte, recursos ocupados, datos escalares de `metadata` y `properties` y todas sus capacidades. Los botones se generan desde `physical_list`: un dispositivo nuevo, incluido uno aprendido con `learn-unknown-device`, aparece con sus capacidades declaradas sin cambiar la consola. Las capacidades declaradas por el dispositivo llevan la marca `declared`.
- **Plug and play:** cuando discovery informa de una conexión, aparece una banda con las etapas *Connected → Identified → Adapter deployed → Registered → Capabilities*. Un dispositivo desconocido aparece en ámbar con su VID:PID; al desenchufar, la banda se marca en rojo y el panel del dispositivo pasa a offline tras el timeout de heartbeat.
- **Spotlight:** el último resultado. Las capturas muestran la vista y el marcador ArUco verificado; `vision.detect.v1` dibuja las cajas sobre la foto analizada y `vision.ocr.v1` los polígonos y el texto. Si la inferencia se hizo sobre un frame en vivo que no se subió, se dibuja sobre un lienzo del mismo tamaño y se indica.
- **Brazo:** modelo cinemático del URDF oficial del B601-DM (Seeed-Projects/reBot-DevArm, commit `b62b027`) movido por el último estado articular conocido. Se arrastra para orbitar. El estado sale de resultados `joints[{joint_id, position_rad}]`, `joints_rad[6]` + `gripper_rad`, o `{joint_id, position_rad}` de un movimiento, y de `properties.joints` en el heartbeat si un adaptador lo publica. El líder (IDs 0–6) se desplaza un índice. Los ángulos se dibujan como radianes nominales del URDF; el cero de un encoder real puede diferir. El panel lateral ofrece `Read joints`, pasos por articulación, pinza y home si el brazo declara esas capacidades.
- **Actions:** operaciones recientes con hora, quién la pidió (`agent`, `voice`, `operator`, `system`), dispositivo, resumen de parámetros y resultado, estado y latencia, intercaladas con eventos clave (dispositivo que entra o sale, vista aceptada, nota del agente, respuesta humana). Un clic lleva la operación al spotlight.
- **Voice:** eventos `voice.transcription` (lo oído), `voice.decision`/`voice.action` (pasos) y `voice.response` (respuesta del agente) del journal. Si existe `GET /api/operator/voice-events`, la consola también lo consulta.
- **Aprobación (§10.4):** la pestaña actúa como el dispositivo `operator-ui`. Un prompt del agente o la aprobación de la misión aparece abajo con botones grandes; la respuesta usa la ruta de interacción del §10. `Request approval` deja elegir la pantalla (operator-ui o StickS3).

## Acciones manuales

Cada capacidad lista abre un formulario generado desde su `input_schema` (enum, números con rango, texto, booleanos, vectores fijos o JSON). Las capacidades integradas tienen formularios propios: vista para `vision.capture.v1`, fuente (frame en vivo o foto guardada de la misión) para detección y OCR, texto y opciones para la pantalla. Si no hay misión abierta, la primera acción abre una "Operator console session" con el modo del perfil del servidor. Esa misión bloquea `mission.create` del agente (una sola misión abierta), así que cancélala con `Cancel` antes de que OpenClaw empiece la suya.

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
- **Brazo:** cualquier capacidad `arm.*` aparece sola. Para animar el modelo, devuelve posiciones con alguno de los formatos de la sección Brazo.
