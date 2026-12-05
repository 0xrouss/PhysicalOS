# PhysicalOS

**A body for OpenClaw, built from whatever you plug in.**

Each device says what it can do. OpenClaw picks it up over MCP and uses it when you ask out loud.

PhysicalOS gives OpenClaw, the AI agent, a modular physical body over MCP. Each device declares its own capabilities: a camera can capture, detect objects and read text, a screen can show a message or ask a person to choose, an arm can move, grip and play named gestures. OpenClaw and the operator console are both built from those declarations, so a new device works without changing either of them. Plugging in a device grows the body. When a device is unplugged, its capabilities disappear and the rest of the body keeps working.

- **Four MCP tools.** `physical_list` shows the body, `physical_execute` runs a capability or mission step, `physical_status` follows the result, and `physical_when` runs actions when a device observation meets a condition. PhysicalOS validates each call and keeps the evidence.
- **Plug and play.** Discovery recognizes a USB device, deploys its adapter and registers its capabilities. The console shows each step as it happens.
- **Use the body.** The [`physical-os`](skills/physical-os/SKILL.md) skill lists what the body can do, picks the right capability, checks its status and says what it did.
- **Grow the body.** The [`learn-unknown-device`](skills/learn-unknown-device/SKILL.md) skill probes a device PhysicalOS has never seen, writes down its capabilities from its datasheet, tests them live and registers it, with no new code.
- **Voice.** Hold the M5StickS3 button and ask. OpenClaw picks the capability and the console shows what it heard and what it did.
- **Simulation is labeled.** Simulated devices and their results are always marked as such, in the console and in what the agent reports.

Try it without hardware:

```sh
uv sync
uv run python -m adapters.seeed_arm.sdk_setup   # once, for the simulated arm
uv run physical-os demo                         # server, simulated body and the console, already signed in
```

The OpenClaw skills are in [`skills/`](skills/README.md). Hardware in this build: PineaCam cameras, an M5StickS3 screen with voice, and a Seeed reBot B601-DM arm.

Any hardware. One body.

---

**Especificación técnica.** Lo que sigue es el documento de diseño en español: contexto, decisiones, contratos y criterios de aceptación. El código del repositorio lo implementa; donde el texto y el código no coincidan, manda el código y sus pruebas.

**Versión del documento:** 0.1 · **Fecha de referencia:** 4 de diciembre de 2026. **Contexto inicial:** ClawHack Shenzhen. La entrega indicada por la organización es el 5 de diciembre a las 16:00, hora de China (UTC+8).

Este documento distingue entre **decisiones del proyecto**, **capacidades documentadas por fabricantes** y **comprobaciones pendientes sobre las unidades reales**. Las fuentes oficiales están reunidas al final. No es necesario leer conversaciones anteriores para implementar el proyecto.

**Navegación:** visión y demo en 1–3; arquitectura y contratos en 4–12; hardware en 13; interfaz y operación en 14–16; plan y pruebas en 17–18; instrucciones para empezar en 20. Si vas a implementar, comienza leyendo 2, 4, 8–12 y 17 antes de crear el esqueleto.

## 1. Visión y resultado que buscamos

Una cámara aporta visión; una pantalla permite interactuar; una lámpara aporta voz, luz y movimiento; un brazo puede aportar manipulación. Physical OS presenta esas funciones a OpenClaw mediante una interfaz común y mantiene el estado del trabajo.

La funcionalidad central es **continuar una misma misión cuando cambia el conjunto de dispositivos**. Un dispositivo nuevo debe cambiar lo que el agente puede hacer. La desaparición de uno debe producir una decisión explícita: utilizar otro recurso compatible, pedir ayuda o dejar la misión en pausa.

El proyecto tiene tres responsabilidades propias:

1. Representar dispositivos, capacidades, disponibilidad y restricciones con contratos comunes.
2. Ejecutar acciones mediante adaptadores, conservar sus resultados y comprobar condiciones de éxito.
3. Permitir que OpenClaw elija la siguiente acción con información actualizada del mundo físico.

**OpenClaw toma las decisiones; Physical OS valida, ejecuta, observa y persiste.** El runtime no debe contener un guion oculto que seleccione automáticamente la siguiente cámara para que la demo parezca autónoma.

MCP es la interfaz entre el agente y Physical OS. La lógica de disponibilidad, evidencia y continuidad es parte de este proyecto. Reutilizaremos SDK y controladores existentes. dimOS y lampOS son posibles proveedores de capacidades; no es necesario reconstruirlos. [S1][S3][S4]

### Conceptos de producto

| Concepto | Significado |
| --- | --- |
| Espacio | Zona de trabajo conocida: una mesa en el MVP. |
| Dispositivo | Un proveedor concreto de capacidades, con identidad y estado. |
| Capacidad | Una función versionada, como capturar una imagen o mostrar una petición. |
| Objeto | La pieza física preparada para la misión. |
| App física | Un objetivo con condiciones de éxito, independiente de marcas e identificadores de hardware. |
| Misión | Una ejecución concreta de una app, con progreso y evidencias persistentes. |
| Operación | Una petición concreta a una capacidad de un dispositivo. |
| Interacción | Una pregunta o instrucción pendiente de respuesta humana. |
| Evidencia | Un resultado almacenado que permite comprobar una observación. |

La primera app es deliberadamente pequeña para demostrar la arquitectura. El producto sigue siendo Physical OS y su capacidad de ejecutar aplicaciones con diferentes combinaciones de aparatos.

## 2. Alcance y prioridades del MVP

### P0: obligatorio

- Un servicio local persistente accesible desde OpenClaw mediante MCP Streamable HTTP.
- Cuatro herramientas MCP: `physical_list`, `physical_execute`, `physical_status` y `physical_when`.
- Registro de dispositivos, capacidades y disponibilidad con desconexión y reconexión.
- Adaptador físico de Pinecone CAM para capturas bajo demanda.
- Adaptador físico de M5Stack CoreS3-Lite para capturas, pantalla y entrada táctil.
- Una misión de documentación de tres caras etiquetadas de un objeto.
- Almacenamiento de imágenes, verificación de marcadores y progreso persistente.
- Decisiones reales de OpenClaw ante una segunda cámara y la pérdida de la primera.
- Aprobación humana del resultado por M5 o por la interfaz local.
- Interfaz web que muestre misión, dispositivos, imágenes y eventos.
- Modo de desarrollo con simuladores claramente identificados.

### P1: únicamente después de cerrar P0

- Adaptador de Lamp para voz, luz o gestos comprobados.
- Una segunda app pequeña que reutilice las mismas capacidades.
- Exportación adicional del resultado, si la ficha HTML local ya funciona.

### Fuera del MVP

- Descubrimiento o generación automática de controladores de hardware desconocido.
- Un sistema operativo de bajo nivel, un framework universal de robótica o un nuevo protocolo sustituto de MCP.
- SLAM, reconstrucción 3D, calibración geométrica entre cámaras o manipulación libre.
- Control de motores a alta frecuencia desde el LLM.
- Enjambres, coordinación entre varios agentes planificadores o ejecución de varias misiones a la vez.
- Marketplace, cuentas de usuario, pagos, aplicaciones móviles y despliegue público.
- Automatizar todos los dispositivos disponibles en el evento.
- Exa, búsqueda web u otros servicios añadidos únicamente para incluir una integración más.

**Criterio de éxito principal:** OpenClaw completa una misión con evidencias físicas, utiliza una cámara incorporada durante la ejecución y continúa tras retirar la inicial, sin perder el progreso ni cambiar las herramientas MCP.

## 3. Misión de referencia y demo

### 3.1 La app

Identificador del template: `document_three_views`.

Petición de ejemplo:

> Documenta este objeto por tres lados. Comprueba qué vistas tienes, pídeme ayuda cuando la necesites y prepara una ficha para que pueda aprobarla.

El objeto del MVP es una pieza o caja preparada, identificada como `demo-object-01`. Se adhieren tres marcadores ArUco de la familia `DICT_4X4_50` a caras distintas:

| Vista | Identificador interno | Marcador |
| --- | --- | --- |
| Frontal | `front` | 10 |
| Lateral | `side` | 11 |
| Posterior | `back` | 12 |

El fixture `three_faces_v1` contiene esa asociación. Las caras son etiquetas de la pieza preparada. Detectar esos marcadores acredita que se han observado las caras etiquetadas; no acredita geometría 3D, calidad industrial ni identificación de cualquier objeto. OpenCV proporciona generación y detección de ArUco. [S11]

Cada vista requiere una captura solicitada para ella, con su marcador visible y una evidencia distinta. El resultado es una ficha HTML local con las tres imágenes, la vista correspondiente, su dispositivo de origen y la fecha. Una descripción generada puede mostrarse como nota del agente, sin utilizarla para determinar el éxito.

### 3.2 Recorrido de demostración

1. Arrancar Physical OS y OpenClaw. La Pinecone está conectada; el M5 aún no participa. La interfaz del portátil permite interacción humana desde el principio.
2. Crear la misión y obtener la vista frontal con Pinecone. El servidor verifica el marcador 10 y muestra `1/3`.
3. Mostrar otra vez la misma cara. La nueva observación no debe incrementar el progreso.
4. El agente solicita al humano una vista lateral. La petición queda pendiente y aparece en pantalla.
5. Incorporar el M5 con su cámara apuntando a la cara lateral. El registro anuncia el nuevo proveedor.
6. Mientras su ejecución sigue activa, OpenClaw recibe el cambio mediante `physical_status`, consulta las capacidades y decide capturar desde el M5.
7. El servidor comprueba el marcador 11. Sólo después de obtener esa evidencia el agente cancela la petición de giro anterior y explica que ya dispone de esa vista.
8. Retirar la Pinecone **entre capturas**. La misión mantiene sus dos evidencias y el registro refleja la pérdida de disponibilidad.
9. OpenClaw utiliza la cámara restante y pide colocar la cara posterior delante de ella. El marcador 12 permite alcanzar `3/3`.
10. El agente solicita aprobación. Un toque real en M5 o una acción del operador en la web aprueba la revisión actual y completa la misión.

El orden de presentación se ensaya, pero las decisiones y resultados se obtienen del estado real. Incorporar una cámara que no ve una cara útil debe conducir a otra decisión, no a incrementar un contador por guion.

### 3.3 Material y disponibilidad

Montaje objetivo: un portátil, una Pinecone, un CoreS3-Lite, cables de datos/alimentación, una pieza con tres marcadores y soportes sencillos para mantener los encuadres.

El correo de la organización describe un fondo compartido de hardware, no una asignación exclusiva. Lamp y brazos son ampliaciones condicionadas a disponibilidad. La impresora, los soportes y los materiales del objeto no constan como incluidos: conseguirlos al principio. Si se reproducen marcadores a mano siguiendo una plantilla, comprobar su detección en ambas cámaras antes de continuar.

Una webcam local o imágenes grabadas sirven para desarrollar. Una segunda Pinecone puede sustituir provisionalmente la cámara M5, manteniendo el M5 como entrada física. Ese montaje debe identificarse como una variante: no demuestra sustitución entre cámaras de dos fabricantes. Ningún simulador cuenta como evidencia física de P0.

## 4. Arquitectura y responsabilidades

```mermaid
flowchart TD
    Agent["OpenClaw: decide la acción"] <-->|"MCP Streamable HTTP"| Runtime["Physical OS: registro y ejecución"]
    Runtime <--> Store["SQLite e imágenes"]
    Runtime <--> UI["Interfaz del operador"]
    Runtime <-->|"HTTP del proyecto"| Devices["Adaptadores Pinecone y M5"]
    Devices --> Evidence["Capturas y respuestas humanas"]
    Evidence --> Runtime
```

### 4.1 Proceso central

Un proceso Python y un único worker, con estado compartido por MCP, API, interfaz y coordinador de operaciones. La misión es independiente de la sesión MCP: desconectar el cliente no borra el trabajo.

Componentes internos:

- **Registro:** identidad, capacidades, sesión activa y disponibilidad.
- **Servicio de operaciones:** validación, entrega, estados y resultados.
- **Servicio de misiones:** condiciones de éxito, vistas aceptadas y revisión humana.
- **Verificador:** decodificación de imágenes y detección de marcadores.
- **Repositorio:** transacciones SQLite y archivos de evidencia.
- **MCP:** traducción de las tres herramientas a servicios internos.
- **API de dispositivos:** registro, heartbeat, comandos y resultados.
- **API de operador e interfaz:** inspección, respuestas humanas y control de demo.

No añadir un broker de mensajes, Redis, una cola distribuida o un segundo backend para el MVP. HTTP con polling es suficiente para el protocolo de los dos dispositivos.

### 4.2 Conexiones

| Tramo | Decisión |
| --- | --- |
| OpenClaw a Physical OS | MCP Streamable HTTP en `http://127.0.0.1:8000/mcp`. |
| Navegador del operador | Interfaz local en `http://127.0.0.1:8000/`. |
| PineaCam al portátil | Peticiones HTTP salientes a la IPv4 del Mac en el enlace USB o en la LAN. |
| M5 al portátil | Peticiones HTTP salientes a la IPv4 del Mac en la LAN. |
| Physical OS a Lamp, opcional | Adaptador en el portátil usando el bridge de lampOS. |
| Physical OS a dimOS, opcional | Cliente de las capacidades MCP que exponga la integración validada. |

Pinecone y M5 no necesitan ejecutar un servidor MCP. Implementan nuestro protocolo de dispositivos. Lamp ya utiliza un puente Foxglove WebSocket con servicios y eventos; las APIs de ese puente no son el protocolo MCP de Physical OS. [S4]

El runtime recibe imágenes y telemetría mediante los adaptadores. OpenClaw solicita acciones de alto nivel y recibe observaciones seleccionadas. No se envía vídeo continuo al modelo ni se utiliza MCP como bucle de control de motores.

En macOS, el demonio de [descubrimiento USB y Wi-Fi](discovery/README.md) identifica y despliega adaptadores de hardware provisionado. En Wi-Fi localiza las PineaCam cuyo perfil indica un host y verifica ambas MAC antes de desplegar. Los adaptadores se registran con el protocolo §10 y el servidor determina su presencia por heartbeat.

## 5. Stack y organización del código

### 5.1 Decisiones de implementación

| Componente | Elección |
| --- | --- |
| Runtime | Python 3.12. |
| Entorno y bloqueo | `uv`, `pyproject.toml` y `uv.lock`. |
| MCP | SDK oficial Python, baseline `mcp==2.3.0`. |
| HTTP y ASGI | FastAPI y Uvicorn, un worker. |
| Contratos | Pydantic; validación estricta de campos y enums. |
| Persistencia | `sqlite3` con claves externas y transacciones explícitas. |
| Visión | `opencv-contrib-python-headless`, como único paquete que instala `cv2`. |
| Interfaz | HTML, CSS y JavaScript servido por el mismo backend. |
| Firmware M5 | C++ con Arduino/PlatformIO, M5Unified, M5GFX y el driver de cámara necesario. |
| Adaptador Pinecone | Python sobre el entorno MaixPy validado en la unidad. |
| Pruebas | pytest; pruebas MCP con cliente real del SDK y ensayo con OpenClaw. |

El SDK oficial consultado utiliza la línea 2.x y la clase `MCPServer`; fijar 2.3.0 evita mezclar ejemplos de generaciones diferentes. No instalar el paquete independiente `fastmcp` ni copiar ejemplos de `FastMCP` 1.x sin una decisión explícita de cambiar de versión. Resolver las demás dependencias, comprobar el primer arranque y comprometer el lockfile. [S12][S13]

La documentación de OpenCV recomienda elegir una sola variante del paquete, porque todas comparten `cv2`. No se necesita `cv2.imshow`; las imágenes se muestran en la web. [S14]

### 5.2 Estructura que deberá crearse

Al principio sólo existe este README. La siguiente estructura es el destino de la implementación, no una lista de archivos ya presentes:

| Ruta | Responsabilidad |
| --- | --- |
| `pyproject.toml`, `uv.lock` | Dependencias, entrypoint y entorno reproducible. |
| `.env.example`, `.gitignore` | Variables documentadas y exclusión de secretos/datos. |
| `src/physical_os/app.py` | Aplicación, lifespan y composición de servicios. |
| `src/physical_os/cli.py` | Arranque, inicialización local, fixtures y diagnóstico. |
| `src/physical_os/models.py` | Contratos y enums comunes. |
| `src/physical_os/registry.py` | Dispositivos, capacidades y disponibilidad. |
| `src/physical_os/operations.py` | Ejecución, entrega, idempotencia y recuperación. |
| `src/physical_os/missions.py` | Progreso, interacciones y aprobación. |
| `src/physical_os/storage.py` | SQLite y archivos. |
| `src/physical_os/vision.py` | Verificación de JPEG y marcadores. |
| `src/physical_os/mcp_server.py` | Las tres herramientas MCP. |
| `src/physical_os/device_api.py` | Protocolo HTTP de dispositivos. |
| `src/physical_os/operator_api.py` | Lecturas de UI y eventos humanos autenticados. |
| `src/physical_os/static/` | Interfaz web, sin otra aplicación frontend. |
| `adapters/pinecone/` | Programa que se ejecuta en Pinecone. |
| `firmware/m5_core_s3_lite/` | Firmware y configuración de compilación. |
| `tests/` | Pruebas de los comportamientos de esta especificación. |
| `fixtures/` | Configuración del objeto y muestras de prueba etiquetadas. |
| `data/` | SQLite, imágenes y resultados locales; excluido de Git. |

Se pueden reunir módulos pequeños para arrancar. Mantener separada la lógica de negocio del transporte y del código específico del fabricante. Identificadores y código en inglés; este documento en español. Interfaz de demo en inglés para el público del evento.

## 6. Modelo de dominio

Los siguientes contratos son propios de Physical OS. `schema_version` vale `1`. IDs de misión, operación, interacción y evidencia los genera el servidor y son opacos; los ejemplos abreviados no fijan su formato final. Usar UTC ISO 8601 para tiempos persistentes y reloj monotónico del servidor para medir disponibilidad.

### 6.1 Dispositivo y capacidades

Campos de `Device`:

| Campo | Tipo y significado |
| --- | --- |
| `device_id` | String estable, por ejemplo `pinecone-01` o `m5-01`. |
| `boot_id` | UUID nuevo al iniciar el adaptador o firmware. |
| `connection_epoch` | Entero persistente asignado por el servidor; aumenta al abrir una sesión nueva, también después de reiniciar el runtime. |
| `label`, `adapter_kind` | Nombre legible y tipo de adaptador. |
| `capabilities` | Lista de capacidades versionadas y propiedades declaradas. |
| `status` | `online`, `offline` o `disabled`, calculado/administrado por el servidor. |
| `last_seen_at` | Última actividad válida recibida por el servidor. |
| `simulated` | Clasificación del proveedor asignada por configuración del servidor. |
| `virtual` | Distingue interfaces de software, como `operator-ui`, de dispositivos físicos. Es independiente de `simulated`. |
| `metadata` | Datos descriptivos, como posición aproximada; no prueban una observación. |

Una capacidad tiene `name`, `properties` y `health` (`ready`, `unavailable`). Su disponibilidad para una operación requiere dispositivo online, capacidad lista y recurso compatible libre. Un heartbeat confirma conectividad, no que la cámara funcione correctamente. El adaptador publica errores de inicialización o captura y actualiza la salud de la capacidad.

Los nombres permitidos y sus schemas viven en el backend. El registro de un aparato no puede crear una función arbitraria, un comando de shell ni una ruta de archivos.

### 6.2 Misión

Campos mínimos: `mission_id`, `template_id`, `fixture_id`, `object_id`, `goal_text`, `mode`, `status`, `result_revision`, `created_at`, `updated_at`, `accepted_views`, `missing_views`, `blockers`, `pending_interactions`, `last_agent_activity_at`.

- `mode`: `physical` o `simulation`, inmutable durante la misión.
- `accepted_views`: mapa de vista a `evidence_id`; sólo lo modifica el verificador.
- `result_revision`: aumenta cuando cambia el conjunto de vistas aceptadas. Las notas del agente no cambian esta revisión.
- `blockers`: información descriptiva, como `no_camera_available` o `waiting_for_human`. No debe afirmar que un agente sigue ejecutándose si no hay actividad reciente.
- `goal_text` conserva la petición; `template_id` y `fixture_id` fijan las reglas de verificación del MVP.

Sólo una misión no terminal por runtime. Devolver `MISSION_BUSY` al intentar crear otra, salvo repetición idempotente de la misma petición.

### 6.3 Operación

Campos mínimos: `operation_id`, `mission_id`, `device_id`, `boot_id`, `connection_epoch`, `capability`, `arguments`, `idempotency_key`, `state`, `eligible_for_progress`, `created_at`, `dispatched_at`, `acknowledged_at`, `finished_at`, `deadline_at`, `result`, `error`.

Persistir la operación antes de entregarla. La operación queda ligada a la sesión del dispositivo elegido; un nuevo arranque no hereda comandos anteriores.

### 6.4 Interacción humana

Campos mínimos: `interaction_id`, `mission_id`, `kind`, `result_revision`, `target_device_id`, `display_operation_id`, `delivered_boot_id`, `delivered_connection_epoch`, `prompt`, `choices`, `state`, `created_at`, `expires_at`, `answered_at`, `answer`.

- `kind`: `guidance` o `approval`.
- `state`: `pending`, `responded`, `cancelled` o `expired`.
- Una interacción conserva su identidad aunque se muestre otra vez; una respuesta debe indicar exactamente a cuál pertenece.
- La operación de mostrar un prompt termina cuando la pantalla confirma mostrarlo. La interacción sigue pendiente hasta respuesta, cancelación o expiración.
- Sólo la presentación confirmada y su sesión vinculada pueden responder. Volver a mostrar una interacción actualiza esa vinculación e invalida la anterior.

Esto permite que la cámara del M5 funcione mientras hay una petición humana en pantalla. El bloqueo es por recurso —cámara, pantalla, voz—, nunca por toda la misión ni por todo el aparato durante una espera humana.

### 6.5 Evidencia y evento

`Evidence` contiene `evidence_id`, `mission_id`, `operation_id`, `device_id`, `boot_id`, `connection_epoch`, `frame_seq`, `captured_at_device`, `received_at`, `sha256`, `mime_type`, `width`, `height`, `storage_path`, `detected_markers`, `target_view`, `validation`, `simulated`.

`Event` contiene `event_id` entero creciente, `type`, `mission_id` opcional, `device_id` opcional, `operation_id` opcional, `created_at` y `payload` compacto. Ejemplos: `device.joined`, `device.offline`, `capability.health_changed`, `capability.properties_changed` (sólo cambian `properties`, como la telemetría articular), `operation.succeeded`, `operation.unknown`, `view.accepted`, `interaction.responded`, `mission.completed`, `agent.note`.

Los heartbeats correctos no generan eventos de UI uno por uno. Se publican cambios de estado relevantes. El cursor de eventos sirve para continuar lecturas; no sustituye al snapshot persistente de la misión.

## 7. Estados e invariantes

### 7.1 Operaciones

| Estado | Significado |
| --- | --- |
| `accepted` | Persistida y todavía no entregada al dispositivo. |
| `running` | Entregada; puede estar esperando ACK o ejecutándose. |
| `succeeded` | Resultado válido recibido y almacenado. |
| `failed` | Hay un error explícito y suficiente información sobre el resultado. |
| `unknown` | Se pudo ejecutar, pero no existe confirmación suficiente. |
| `cancelled` | Se retiró antes de su entrega; no debe ejecutarse. |

Un timeout después del despacho genera `unknown`, no una afirmación de que la acción no ocurrió. Una captura que devuelve JPEG válido puede estar `succeeded` y no añadir ninguna cara: éxito de captura y éxito de misión son cosas distintas.

En el MVP no se reenvían automáticamente operaciones despachadas cuyo resultado es incierto. Una captura nueva se solicita explícitamente con otra clave. Si llega una confirmación tardía de la **misma sesión vigente**, puede resolver una operación `unknown`; conservar el evento de reconciliación. Una sesión antigua no puede modificar la misión.

Un recurso con operación `unknown` permanece reservado hasta recibir un resultado concluyente o renovar la sesión del dispositivo. El agente puede elegir otro proveedor o pedir que se recupere el adaptador; una nueva clave no libera por sí sola el recurso incierto.

### 7.2 Misiones

| Estado | Transiciones principales |
| --- | --- |
| `active` | Ejecuta trabajo; puede pasar a pausa, revisión o cancelación. |
| `paused` | Conserva resultados; requiere `mission.resume` para nuevos trabajos. |
| `awaiting_approval` | Resultado congelado y petición humana vigente. |
| `completed` | Tres vistas verificadas y aprobación válida. Terminal. |
| `cancelled` | Trabajo cerrado sin aprobación final. Terminal. |

Al pedir aprobación se congelan las vistas aceptadas. Una respuesta `reject` cancela la misión con razón `review_rejected`; se puede crear otra misión. Pausar o cancelar invalida las interacciones pendientes. Reanudar una pausa vuelve a `active` y permite solicitar una revisión nueva.

Sólo existe una aprobación pendiente por misión. Si expira, se cancela, pierde su sesión o falla su presentación mientras la misión está `awaiting_approval`, la misión vuelve a `active`, conserva sus vistas y emite la razón. El agente puede solicitar otra aprobación en un proveedor disponible. Esta regla no reactiva una misión que el operador haya pausado o cancelado.

Al pausar o cancelar, convertir atómicamente a `cancelled` las operaciones ordinarias todavía no entregadas. Las ya despachadas se marcan `eligible_for_progress: false`: sus resultados se conservan en el historial, pero no añaden vistas, aunque lleguen después de reanudar. Las operaciones nuevas de la misión activa pueden ser elegibles. Cancelar una misión no equivale a detener físicamente un actuador. La demo P0 utiliza capturas e interfaces; cualquier actuador futuro necesita su propia semántica de parada.

### 7.3 Invariantes obligatorios

1. El agente no puede escribir `verified=true`, añadir vistas aceptadas ni aprobar su propio resultado.
2. El progreso sólo deriva de archivos válidos y verificación del servidor.
3. Una foto repetida de la misma cara no incrementa el número de vistas distintas.
4. Una evidencia no satisface dos vistas; cada vista aceptada utiliza una captura diferente.
5. Una misión física no acepta evidencias simuladas.
6. Un dispositivo offline o una capacidad no disponible no recibe trabajo nuevo.
7. Un cambio de sesión invalida comandos y resultados de la anterior.
8. Una desconexión no elimina evidencias ni reinicia el contador.
9. La aprobación corresponde al `interaction_id` y `result_revision` vigentes.
10. Registrar hardware no equivale a disponer de una imagen desde ese hardware.
11. El modelo recibe disponibilidad y observaciones; las decisiones siguientes no están codificadas en un cronograma de la demo.

## 8. Capacidades conocidas y declaradas

Los nombres incluyen la versión. El núcleo mantiene contratos estrictos para las capacidades conocidas:

| Capacidad | Argumentos | Resultado y recurso |
| --- | --- | --- |
| `vision.capture.v1` | `{}` para una foto libre. Para el reto de tres vistas, `target_view` (`front`, `side` o `back`) con `verify_view: true`. | JPEG nuevo asociado a la operación. Bloquea sólo `camera`. |
| `vision.preview.v1` | `seconds`: 1–120 (60 por defecto). | `{streaming, seconds, fps}` al instante; después la cámara sube frames a `POST /v1/devices/<id>/preview` mientras la consola mire. No es evidencia. Bloquea sólo `preview`. |
| `vision.detect.v1` | `{"source":"frame"}` o `{"source":"evidence","evidence_id":"…"}`. | Detecciones `boxes` con etiqueta, puntuación y rectángulo. |
| `vision.describe.v1` | `question` (la pregunta tal cual); `source`: `camera` (por defecto, hace una foto) o `evidence` con `evidence_id`; `compare_evidence_id` opcional para «¿qué ha cambiado?». | La sirve el servidor en toda cámara con `vision.capture.v1` lista: encola una foto normal, la reduce a 640 px y JPEG 80 y se la pasa a MiniCPM-V (`MODELBEST_API_KEY`; modelo `PHYSICAL_OS_VLM_MODEL`, por defecto `MiniCPM-V-4.7-35B-A3B`). Resultado `{answer, evidence_id, model, latency_ms, fallback}`; sin red, `fallback: true` y la respuesta sale de `vision.detect.v1` sobre la misma foto. |
| `vision.ocr.v1` | Los mismos argumentos que detección. | Líneas `lines` con texto, puntuación y cuadrilátero. |
| `ui.display.v1` | `text`: string de hasta 500 caracteres. | Confirmación de que el mensaje se ha mostrado. Recurso `display`, breve. |
| `ui.prompt.v1` | `prompt`: hasta 500 caracteres; `choices`: 1–3 objetos `{id,label}`. | Crea una interacción de guidance; operación termina al mostrarla. |
| `ui.clear.v1` | `interaction_id`: string. | Retira el aviso concreto si sigue siendo el mostrado. Uso interno para cancelación. |

`ui.clear.v1` es una capacidad interna: el agente utiliza `interaction.cancel`; no puede invocarla directamente mediante `capability.invoke`. El catálogo invocable distingue o filtra las capacidades internas.

Una pantalla admite una sola interacción pendiente presentada. Hasta respuesta, cancelación o expiración, un `ui.display` o un nuevo `ui.prompt` que la sustituya devuelve `DEVICE_BUSY`. La cámara permanece disponible. Esta reserva de presentación es independiente de que la operación de mostrar ya haya terminado.

`vision.capture.v1` significa **capturar después de recibir el comando**. No devuelve la última imagen en caché como si fuera nueva. El adaptador puede conservar los bytes de esa misma captura para retransmitir una subida fallida.

Detección y OCR reservan `camera` y `npu` para un fotograma nuevo, o sólo `npu` para un JPEG guardado de la misma misión. Sus resultados incluyen modelo, dimensiones, tiempo de inferencia y un indicador de truncado. Sólo el flujo de captura y verificación puede aportar una vista aceptada.

El operador web aparece como dispositivo virtual `operator-ui`, con capacidades de pantalla e interacción. `physical_list` lo distingue de hardware físico y no lo cuenta como fabricante ni sensor para la demo. Su presencia se considera disponible mientras la UI mantiene su sesión activa.

Propiedades recomendadas de cámara: `max_width`, `max_height`, `output_mime_types`, `position_hint`. En P0, el servidor valida decodificación y marcador; no necesita resolver coordenadas entre cámaras.

Para ampliar el catálogo, añade el nombre versionado a la lista `capabilities` de la credencial local del dispositivo. El adaptador registra ese nombre junto a `health`, `input_schema` y `output_schema` en §10. Usa JSON Schema Draft 2020-12 autocontenido, de hasta 16 KiB por esquema. Por ejemplo, `env.temperature.v1` puede declarar argumentos vacíos y devolver `{"celsius": 21.5}`. El [manifiesto del sensor de ejemplo](skills/learn-unknown-device/examples/manifest.json) contiene ambos esquemas. El servidor valida cada invocación y su resultado con el contrato de ese proveedor y serializa las operaciones declaradas de cada dispositivo en el recurso `device`.

## 9. Contrato MCP

El servidor expone exactamente tres herramientas con nombres estables. El registro de dispositivos cambia dentro del runtime, sin cambiar esos nombres ni sus schemas durante una misión.

Las entradas se validan en el servidor; rechazar campos desconocidos. Las lecturas son de sólo lectura. `physical_execute` es una herramienta mutadora: no marcarla como inocua o de sólo lectura en sus anotaciones MCP.

### 9.1 `physical_list`

Entrada:

```json
{
  "capability": "vision.capture.v1",
  "online_only": true
}
```

`capability` es un filtro opcional por nombre exacto, incluidos los nombres declarados por dispositivos. `online_only` vale `true` por defecto. La respuesta incluye `registry_revision`, `devices`, salud de capacidades, recursos ocupados y propiedades. Las capacidades declaradas incluyen `declared_by_device: true` y sus dos esquemas. Detección y OCR incluyen los esquemas del núcleo. Máximo 32 dispositivos en P0; no introducir paginación antes de necesitarla.

Cada dispositivo devuelto debe dejar claros `device_id`, `boot_id`, `connection_epoch`, `simulated`, `virtual`, `status` y capacidades. El agente selecciona un proveedor concreto para la siguiente operación.

### 9.2 `physical_execute`

Entrada común: `action`, `idempotency_key` y los campos propios de esa acción. Usar una unión discriminada Pydantic internamente y comprobar que el JSON Schema publicado funciona con el cliente real. Los campos incompatibles con la acción deben fallar, no ignorarse.

| `action` | Campos propios requeridos | Efecto |
| --- | --- | --- |
| `mission.create` | `template_id`, `fixture_id`, `goal_text`, `mode` | Crea la misión y fija el objeto del fixture. |
| `mission.note` | `mission_id`, `text`; opcional `related_operation_ids` | Añade una explicación visible del agente, sin modificar pruebas ni progreso. |
| `mission.pause` | `mission_id`, `reason` | Pausa e invalida interacciones pendientes. |
| `mission.resume` | `mission_id` | Reanuda una misión pausada. |
| `mission.cancel` | `mission_id`, `reason` | Cierra la misión e invalida interacciones. |
| `mission.request_approval` | `mission_id`, `device_id` | Comprueba tres vistas y crea la interacción de aprobación en el proveedor elegido. |
| `capability.invoke` | `mission_id`, `device_id`, `connection_epoch`, `capability`, `arguments` | Valida y crea una operación. |
| `interaction.cancel` | `mission_id`, `interaction_id`, `reason` | Cancela una pregunta obsoleta; intenta retirarla de la pantalla. |

La acción de aprobación requiere un dispositivo online con `ui.prompt.v1`. El servidor crea las opciones `approve` y `reject`; no acepta que el LLM inyecte una respuesta. `ui.prompt.v1` invocada directamente crea sólo guidance, nunca aprobación.

Crear misión:

```json
{
  "action": "mission.create",
  "idempotency_key": "demo-create-001",
  "template_id": "document_three_views",
  "fixture_id": "three_faces_v1",
  "goal_text": "Documenta las tres caras del objeto y prepara la ficha para revisión.",
  "mode": "physical"
}
```

Solicitar captura:

```json
{
  "action": "capability.invoke",
  "idempotency_key": "demo-capture-side-001",
  "mission_id": "mission_01",
  "device_id": "m5-01",
  "connection_epoch": 2,
  "capability": "vision.capture.v1",
  "arguments": {
    "target_view": "side",
    "verify_view": true
  }
}
```

Respuesta inmediata de ejemplo:

```json
{
  "schema_version": 1,
  "ok": true,
  "mission_id": "mission_01",
  "operation_id": "op_02",
  "state": "accepted",
  "next_event_id": 34
}
```

Para cualquier capacidad declarada, usa el `device_id` y la `connection_epoch` del proveedor elegido y envía un objeto `arguments` conforme a su `input_schema`. La herramienta confirma la aceptación y la operación continúa de forma asíncrona. La UI y el agente consultan el mismo resultado persistente.

**Idempotencia:** guardar la clave y el hash de la petición normalizada. Misma clave y mismos argumentos devuelven el resultado/ID existente. Misma clave con otros argumentos devuelve `IDEMPOTENCY_CONFLICT`. Una nueva observación deliberada utiliza otra clave. Esto evita duplicar peticiones lógicas y no promete ejecución física exactamente una vez.

### 9.3 `physical_status`

Entrada: exactamente uno de `mission_id` u `operation_id`; además `after_event_id` opcional, `wait_ms` de 0 a 10000 e `include_images`, falso por defecto. `include_images: true` se admite para una consulta por `operation_id` que tenga evidencia; una consulta de misión devuelve referencias y metadatos.

```json
{
  "mission_id": "mission_01",
  "after_event_id": 34,
  "wait_ms": 10000,
  "include_images": false
}
```

La respuesta contiene snapshot actual, hasta 100 eventos posteriores, `next_event_id`, `has_more`, `registry_revision` y hora del servidor. Una consulta de misión incluye eventos globales de disponibilidad que puedan afectar al plan, además de sus propios eventos. Si hay eventos disponibles responde inmediatamente; si no, espera hasta el límite y devuelve el snapshot aunque no haya cambios. No mantener transacciones SQLite abiertas durante esa espera.

El snapshot de misión incluye `accepted_views`, `missing_views`, `pending_interactions`, `in_flight_operations`, `blockers` y dispositivos actuales. Una consulta de operación incluye el estado, error si existe y evidencias. En una operación declarada, de detección o de OCR, `snapshot.result.result` contiene el valor devuelto por el dispositivo y `snapshot.result.simulated` indica su procedencia. Los resultados de simulación quedan fuera de la evidencia física.

Para enseñar la fotografía al modelo, `physical_status` con `include_images: true` devuelve **un bloque nativo de imagen MCP** (`image`, base64, `mimeType`) junto con el resultado estructurado. La URL local es útil para la web, pero no garantiza por sí sola que el modelo vea la imagen. Guardar la imagen original y devolver como máximo una copia de tamaño acotado por llamada. Verificarlo con el modelo y cliente reales. [S15]

### 9.4 Errores estables

Errores de dominio: `INVALID_ARGUMENT`, `MISSION_BUSY`, `MISSION_NOT_ACTIVE`, `DEVICE_OFFLINE`, `CAPABILITY_UNAVAILABLE`, `DEVICE_BUSY`, `STALE_SESSION`, `IDEMPOTENCY_CONFLICT`, `NO_VALID_EVIDENCE`, `APPROVAL_NOT_READY`, `STALE_INTERACTION`, `UNSUPPORTED_CAPABILITY`, `PAYLOAD_TOO_LARGE`, `UNAUTHORIZED`.

Devolver código, mensaje útil y posibilidad de reintento explícita. Los errores se representan como resultado MCP de error con detalle estructurado compatible con el SDK; no devolver stack traces ni tokens. Que una operación esté `unknown` es un estado consultable, no un éxito ni un error de transporte inventado.

## 10. Protocolo HTTP de dispositivos

Estas rutas son **APIs nuevas del proyecto**, no endpoints que vengan instalados en Pinecone o M5. Implementar primero el cliente simulado y después los adaptadores físicos contra el mismo contrato.

### 10.1 Registro y sesión

Los dispositivos reciben por configuración `PHYSICAL_OS_DEVICE_URL`, su `device_id` y un token asociado a esa identidad. Inician conexiones salientes al portátil; el servidor no necesita descubrirlos escaneando la red.

Registro de ejemplo:

```json
{
  "schema_version": 1,
  "device_id": "m5-01",
  "boot_id": "3cc536c8-3893-4985-90b6-9c5e0abc448c",
  "label": "M5 lateral",
  "adapter_kind": "m5_core_s3_lite",
  "capabilities": [
    {
      "name": "vision.capture.v1",
      "health": "ready",
      "properties": {
        "max_width": 320,
        "max_height": 240,
        "output_mime_types": ["image/jpeg"],
        "position_hint": "side of demo table"
      }
    },
    {"name": "ui.display.v1", "health": "ready", "properties": {}},
    {"name": "ui.prompt.v1", "health": "ready", "properties": {}},
    {"name": "ui.clear.v1", "health": "ready", "properties": {}}
  ]
}
```

Respuesta:

```json
{
  "schema_version": 1,
  "device_id": "m5-01",
  "boot_id": "3cc536c8-3893-4985-90b6-9c5e0abc448c",
  "connection_epoch": 2,
  "heartbeat_interval_ms": 2000,
  "poll_interval_ms": 500,
  "offline_after_ms": 8000,
  "registry_revision": 7
}
```

La respuesta clasifica también `simulated` y `virtual` según configuración del servidor. El dispositivo no puede promocionarse de simulador a hardware real declarando otro valor.

Un registro repetido del mismo arranque mientras la sesión sigue vigente devuelve la misma época. Un arranque nuevo, una reconexión después de declarar offline o una recuperación tras reinicio del runtime abre una época nueva. Todos los mensajes posteriores incluyen `boot_id` y `connection_epoch`. Una respuesta `STALE_SESSION` obliga a registrarse de nuevo y descartar comandos de la sesión anterior.

Las capacidades ajenas al catálogo conocido requieren ambos esquemas al registrarse. El heartbeat puede enviar sólo el nombre y la salud de una capacidad declarada. El contrato se conserva durante la sesión y sus cambios requieren una nueva época. Los nombres conocidos siempre usan el contrato del núcleo.

### 10.2 Endpoints

| Método y ruta | Entrada / comportamiento |
| --- | --- |
| `POST /v1/devices/register` | Registro anterior; valida token, identidad y capacidades permitidas. |
| `POST /v1/devices/{device_id}/heartbeat` | Sesión y salud actual de capacidades. Actualiza presencia. |
| `POST /v1/devices/{device_id}/poll` | Sesión. Devuelve un comando o `{"command": null}`. |
| `POST /v1/devices/{device_id}/operations/{operation_id}/ack` | Sesión. Confirma recepción de un comando. |
| `POST /v1/devices/{device_id}/operations/{operation_id}/image` | Multipart: `metadata` JSON y `image` JPEG binario. Finaliza una captura válida. |
| `POST /v1/devices/{device_id}/operations/{operation_id}/result` | Resultado JSON conforme al contrato de la capacidad, o error de ejecución. Una captura exitosa se finaliza vía `/image`. |
| `GET /v1/devices/{device_id}/operations/{operation_id}/input-image` | JPEG de la misma misión para detección u OCR con `source: "evidence"`, después del despacho. Requiere Bearer, `X-Boot-Id` y `X-Connection-Epoch` del dispositivo destinatario. |
| `POST /v1/devices/{device_id}/interactions/{interaction_id}/response` | Sesión, presentación, revisión y opción seleccionada por el humano. |

Se utiliza POST para reclamar comandos porque esa acción cambia su estado. No implementar esa entrega como un GET cacheable con efectos físicos.

El polling empieza en 500 ms y los heartbeats en 2 s. Tras 8 s sin actividad autenticada válida, el dispositivo queda offline. Son valores iniciales configurables, no garantías de latencia. Seguir enviando heartbeats mientras se procesa una captura; no bloquear la tarea de red con la cámara o la pantalla.

### 10.3 Entrega y finalización

Al responder a un poll, el servidor selecciona una operación `accepted`, la marca `running` y guarda `dispatched_at` **antes** de enviar el comando. No vuelve a entregarla automáticamente. Si se pierde esa respuesta, la operación podrá quedar `unknown`; ese resultado es más honesto que duplicar un efecto cuya ejecución no conocemos.

Antes de despachar, volver a validar misión, interacción y sesión: capturas y peticiones normales requieren misión `active`; presentar una aprobación requiere `awaiting_approval` e interacción vigente; un `ui.clear.v1` interno puede ejecutarse para retirar una petición invalidada aunque la misión haya terminado. Cancelar las entradas de cola obsoletas sin enviarlas.

Comando de ejemplo:

```json
{
  "command": {
    "schema_version": 1,
    "operation_id": "op_02",
    "mission_id": "mission_01",
    "device_id": "m5-01",
    "boot_id": "3cc536c8-3893-4985-90b6-9c5e0abc448c",
    "connection_epoch": 2,
    "capability": "vision.capture.v1",
    "arguments": {"target_view": "side", "verify_view": true},
    "execution_timeout_ms": 20000
  }
}
```

El dispositivo confirma el comando y lo ejecuta una sola vez dentro de su proceso. Mantiene una pequeña caché de IDs recientes para reconocer duplicados accidentales. Un reinicio abre otra sesión y no recupera acciones antiguas automáticamente.

Para cámara, `/image` devuelve `evidence_id`, resultado de validación y estado de operación. No hace falta un segundo mensaje de éxito. Un supuesto éxito de cámara enviado a `/result` sin imagen no satisface el contrato.

Para pantalla, `/result` informa de `displayed: true` y, si procede, el `interaction_id`. La operación termina cuando se confirma la presentación, no cuando el humano responde. El dispositivo habilita los botones después de esa confirmación.

Los comandos de prompt llevan además este bloque de entrega, **generado por el servidor**, como hermano de `arguments` dentro de `command`:

```json
{
  "interaction": {
    "interaction_id": "interaction_03",
    "kind": "approval",
    "result_revision": 3
  }
}
```

El `display_operation_id` es el `operation_id` del comando. Los argumentos contienen `prompt` y `choices`; este bloque aporta la identidad y revisión que firmware y navegador deben conservar para `/result` y `/response`. El LLM no puede suministrar ni cambiar el bloque de entrega. Una interacción de guidance utiliza `kind: "guidance"` y `result_revision: null`.

Repetir un ACK, resultado o upload idéntico devuelve el resultado existente. Un contenido diferente para una operación ya finalizada genera conflicto. En un fallo de subida se retransmiten **los mismos bytes**, con el mismo `frame_seq`; no se toma silenciosamente otra foto con el mismo `operation_id`.

Plazos iniciales: 20 s para captura, 5 s para confirmar una presentación y 120 s para una respuesta humana. Hacerlos configurables y medirlos con las unidades reales. Una operación `accepted` cuyo dispositivo desaparece puede cerrarse con error de no entrega; una ya despachada sin confirmación queda `unknown`.

### 10.4 Respuestas humanas y dispositivo web

Una respuesta contiene `interaction_id`, `display_operation_id`, `result_revision` cuando es aprobación, `choice_id`, `boot_id` y `connection_epoch`. El servidor exige interacción pendiente, opción válida, presentación confirmada, sesión vigente y revisión correcta. Un toque antiguo no puede aprobar una petición nueva.

`operator-ui` utiliza los mismos servicios de registro, polling y resultado a través de las rutas anteriores, con credencial de operador y acceso restringido a loopback. Su identidad, `virtual: true`, `simulated: false` y capacidades están fijadas por el servidor. El navegador genera un `boot_id` al abrir la sesión, envía heartbeat y confirma los prompts después de pintarlos. Abrir la web no crea actividad humana de aprobación por sí mismo.

Sólo una sesión web de control activa en P0. Recargarla abre una sesión nueva e invalida presentaciones anteriores. Si desaparece la interfaz que mostraba una interacción, el agente cancela esa petición y solicita otra en un proveedor disponible. No se transfieren respuestas antiguas al nuevo destino.

Al registrarse en una época nueva, firmware y navegador limpian avisos y botones de la anterior antes de aceptar comandos. La misma interacción no puede quedar respondible en dos pantallas o sesiones a la vez.

`interaction.cancel` invalida la petición inmediatamente en el servidor. Una operación interna `ui.clear.v1` intenta retirarla del dispositivo; si éste está offline, la petición sigue cancelada aunque su pantalla aún muestre el texto. El firmware limpia una petición sólo si el identificador coincide con el que está mostrando.

## 11. Capturas, evidencia y verificación

### 11.1 Metadatos de una subida

```json
{
  "schema_version": 1,
  "boot_id": "3cc536c8-3893-4985-90b6-9c5e0abc448c",
  "connection_epoch": 2,
  "frame_seq": 17,
  "captured_at_device": null,
  "width": 320,
  "height": 240,
  "mime_type": "image/jpeg"
}
```

El dispositivo, misión y vista objetivo se obtienen de la operación autenticada; no se aceptan como verdad campos arbitrarios del upload. `frame_seq` aumenta por captura dentro del arranque. Un reloj del dispositivo sin sincronizar no demuestra frescura: el contrato exige capturar tras recibir la petición, y el servidor registra entrega y recepción.

Para un nuevo `operation_id`, rechazar un `frame_seq` ya utilizado en esa sesión. Para retransmisión de la misma operación, permitir el mismo número sólo si los bytes coinciden. El hash detecta duplicados; no constituye prueba criptográfica de procedencia del mundo físico. El MVP confía en los adaptadores que hemos configurado.

### 11.2 Pipeline del servidor

1. Validar credencial, operación, sesión, tipo de contenido y tamaño.
2. Leer con límite de bytes; no cargar un cuerpo arbitrariamente grande en memoria.
3. Decodificar JPEG. Verificar dimensiones reales; no confiar sólo en los metadatos declarados.
4. Calcular SHA-256 y escribir a archivo temporal con nombre generado por el servidor.
5. Renombrar el archivo de forma atómica a su ubicación definitiva.
6. Detectar ArUco `DICT_4X4_50` en el portátil.
7. En una transacción, registrar evidencia, resultado de operación y, si corresponde, la vista aceptada y su evento.
8. Responder al dispositivo sólo después de confirmar la transacción.

Límites iniciales: JPEG hasta 2 MiB y hasta 1280×960 píxeles. Capturas recomendadas: Pinecone 640×480 y M5 320×240. Son elecciones del proyecto; cualquier cambio debe mantenerlos coherentes entre el backend y los adaptadores. La copia de imagen que se envía al modelo se limita a 512 KiB; conservar el original para la ficha.

Si una interrupción deja un archivo sin fila de base de datos, tratarlo como huérfano y no como evidencia aceptada. Al iniciar, comprobar que las evidencias referenciadas existen; una falta de archivo bloquea la aprobación y se muestra claramente.

### 11.3 Regla de aceptación de vistas

Aceptar una vista únicamente si:

- La misión está `active` y permite ese proveedor según `mode`.
- La operación es una captura para esa misión con `target_view` y `verify_view: true`. Una captura sin `verify_view` es una foto libre: termina `succeeded` con `validation.reason: not_requested` y no pasa por el detector.
- La operación mantiene `eligible_for_progress: true`.
- La imagen es válida y procede de la sesión autorizada.
- El detector encuentra el ID asignado a `target_view` en el fixture.
- No se ha aceptado ya esa vista y la evidencia/hash no está asignada a otra vista.

Los demás marcadores detectados se guardan como observación. No completan automáticamente otras vistas de la misión. Una fotografía con varios marcadores puede acreditar sólo la vista solicitada por esa operación.

Si el JPEG es correcto pero muestra una cara repetida, otro marcador o ninguno, la captura puede terminar `succeeded` con `validation.accepted: false` y una razón. El agente usa esa observación para cambiar de cámara, pedir otro encuadre o reconocer que no puede avanzar.

En P0 se mantiene la primera evidencia válida de cada vista. La sustitución editorial de imágenes aceptadas queda fuera de alcance. Para repetir el resultado completo se crea otra misión, conservando el historial de la anterior.

### 11.4 Preparación de marcadores

Generar imágenes desde el mismo diccionario que utiliza el detector, con margen blanco suficiente. Empezar con marcadores de unos 6–10 cm, ajustando tamaño y distancia mediante una captura real de cada cámara. Ese tamaño es una sugerencia de montaje, no un requisito del algoritmo.

Evitar reflejos, inclinaciones extremas y marcadores que ocupen muy pocos píxeles. La primera prueba física debe reconocer los tres IDs en ambas cámaras. No añadir OCR, reconocimiento general de objetos ni otro modelo de visión para resolver esta condición de éxito.

## 12. Bucle del agente y cambios de hardware

### 12.1 No hay un despertar implícito por MCP

Modificar el registro de Physical OS o actualizar la web no inicia automáticamente un turno nuevo de OpenClaw. El MVP mantiene una ejecución activa que consulta estado mediante herramientas. Si la ejecución termina, el operador pide explícitamente continuar la misión. Un webhook que abra turnos nuevos sería una ampliación independiente.

El bucle recomendado es:

1. Crear la misión, o leer la ya existente si se está reanudando.
2. Consultar el estado y las capacidades disponibles.
3. Elegir una acción útil para una vista pendiente.
4. Registrar una explicación breve con `mission.note`, sin pretender exponer razonamiento interno detallado.
5. Invocar la capacidad o solicitar una interacción humana.
6. Consultar el resultado y sus evidencias con `physical_status`.
7. Mientras espera, consultar eventos con `after_event_id` y `wait_ms` de hasta 10000.
8. Ante un cambio de dispositivo, volver a listar capacidades antes de actuar.
9. Al completar las vistas, solicitar aprobación y esperar el evento humano.
10. Terminar al completar/cancelar, o pausar con una razón al agotar el presupuesto de espera.

El servidor puede detectar un evento, verificar un marcador y actualizar estados. La decisión de aprovechar la nueva cámara o pedir un giro pertenece a OpenClaw.

### 12.2 Política de sesión del MVP

- Presupuesto inicial de demostración: cinco minutos de ejecución, configurable.
- Una llamada de espera no supera diez segundos.
- No repetir una llamada fallida sin observar antes el estado.
- Tras dos capturas sin progreso de la misma vista y proveedor, pedir ayuda o elegir otro recurso; no entrar en bucle indefinido.
- Antes de una acción nueva, comprobar que la misión sigue activa y la sesión del proveedor es la actual.
- Una observación antigua se conserva como evidencia histórica, pero no describe necesariamente lo que hay ahora delante de la cámara.
- Al pausar, escribir una nota con lo que falta y cómo continuar.

### 12.3 Instrucciones que debe recibir OpenClaw

El siguiente bloque se usará como guía del servidor MCP y como prompt de arranque de la demo. Si el host limita el tamaño de las instrucciones del servidor, conservar esta versión compacta:

> Eres el agente de Physical OS. Usa physical_list, physical_execute y physical_status para cumplir la misión. Consulta las capacidades disponibles antes de elegir un dispositivo. No supongas que una cámara observa una cara por su nombre: solicita una captura y utiliza el resultado verificado. El backend es la autoridad sobre accepted_views y missing_views. Registra cambios de plan con mission.note. Mientras esperas una respuesta o nueva capacidad, usa physical_status con cursor y wait_ms de hasta 10000; vuelve a consultar dispositivos cuando cambien. Si una nueva captura satisface una vista, cancela las instrucciones humanas que hayan quedado obsoletas. Conserva el progreso cuando desaparezca un dispositivo. No apruebes el resultado tú mismo: utiliza mission.request_approval y espera la respuesta real. Si no puedes avanzar, pausa la misión con una razón. No afirmes que una operación unknown se completó o no ocurrió. Distingue dispositivos y evidencias simulados de los físicos.

El modelo configurado en OpenClaw debe poder usar herramientas y recibir imágenes. La comprobación de marcadores sigue siendo determinista en el servidor. No ejecutar un segundo LLM planificador dentro de Physical OS en el MVP.

## 13. Adaptadores físicos

### 13.1 Pinecone CAM

La documentación de OpenBMB identifica el dispositivo con el entorno MaixCAM2/MaixPy y permite extender herramientas. Su disponibilidad concreta de shell, SDK, permisos y cámara debe comprobarse con la unidad prestada. El acceso a modelos de OpenBMB requiere conexión y vinculación; la captura local inicial no debe depender de una llamada a esos modelos. [S5]

Ruta de implementación:

1. Obtener acceso de desarrollo y anotar versión del sistema y SDK.
2. Comprobar si otra aplicación mantiene la cámara ocupada. Coordinar su cierre normal con el soporte del dispositivo cuando sea necesario.
3. Conseguir una captura local con MaixPy, empezando en 640×480.
4. Convertir a JPEG y comprobar que el portátil puede decodificarla.
5. Añadir registro, heartbeat, polling y upload según la sección 10.
6. Publicar `vision.capture.v1` como ready sólo después de la prueba de captura.

MaixPy documenta `camera.Camera(...)`, `read()` y conversión a JPEG; su tutorial de envío de imágenes muestra la transferencia binaria. Usar las firmas de la versión instalada, sin inventar una API HTTP preexistente. [S6][S7]

El adaptador captura una vez por operación, mantiene el JPEG mientras necesita retransmitirlo y libera los recursos al terminar. Las credenciales y la URL LAN son configuración del adaptador, no constantes en el repositorio.

El [adaptador PineaCam](adapters/pinecone/README.md) incluye diagnóstico y despliegue por SSH, con perfiles separados para dos cámaras USB o Wi-Fi.

La [detección y OCR](adapters/pinecone/README.md#detección-y-ocr-local) se ejecutan localmente en la cámara. MCP puede invocarlos sobre un fotograma nuevo o una captura de la misión.

### 13.2 M5Stack CoreS3-Lite

La placa incorpora ESP32-S3, Wi-Fi de 2,4 GHz, cámara GC0308 de 0,3 MP y pantalla táctil. Verificar que la unidad es CoreS3-Lite y no otro modelo cuyo nombre se parezca. Utilizar pinout e inicialización oficiales del modelo exacto. [S8]

Configuración inicial propuesta:

- M5Unified y M5GFX para base y pantalla.
- Driver `esp32-camera` compatible con la placa y las versiones fijadas del framework.
- Cámara RGB565 a 320×240, PSRAM activa y un framebuffer inicialmente.
- Conversión por software a JPEG antes del upload.
- Tarea de red/polling que no impida procesar eventos táctiles.

**GC0308 no ofrece JPEG nativo en la tabla de formatos del driver.** Espressif documenta formatos RGB/YUV y conversión de frames; usar `frame2jpg` o la función compatible de la versión fijada, liberar el JPEG y devolver siempre el framebuffer, también en error. El código de referencia de M5 utiliza RGB565. [S9][S16]

El repositorio antiguo `M5CoreS3` se declara deprecated y remite a M5Unified y M5GFX. Puede consultarse como referencia de cámara y alimentación, pero no elegirlo como dependencia nueva por defecto. Revisar la inicialización de alimentación, expansor y reset: un ejemplo genérico de ESP32-CAM no basta. [S10]

Primero demostrar captura y JPEG con la red activada. Después añadir pantalla y respuesta táctil. La UI presenta textos breves y botones grandes. La operación de mostrar un prompt termina pronto; una interacción pendiente no mantiene ocupado el recurso cámara.

La variante [StickS3 con UIFlow2/MicroPython](firmware/m5_stick_s3/README.md) cubre la interacción con botones. Se provisiona como `stick-01` con las tres capacidades de pantalla de §8 y se comunica por HTTP sobre Wi-Fi.

### 13.3 Lamp, opcional

El adaptador viviría en el portátil y traduciría las capacidades del bridge de lampOS a los contratos del runtime. El bridge publica servicios y topics; algunas peticiones de gesto se aceptan primero y terminan mediante un evento posterior. No tratar aceptación como finalización. [S4]

Para el primer extra, elegir una sola función validada, como pronunciar una instrucción. La cámara de Lamp puede ser otro proveedor si se valida su acceso. No basar P0 en la disponibilidad de Lamp ni prometer que su luz mejora fotografías sin medirlo.

### 13.4 Robots, posteriores

dimOS ofrece capacidades y acceso MCP que podemos reutilizar. Añadir un robot sólo si existe una rutina fiable, disponible y útil para la misma misión. Registrar exactamente qué hardware y configuración se han probado. La presencia de un modelo de robot en un tutorial no garantiza que estén disponibles su variante, compute o accesorios en el evento. [S3]

El [adaptador del reBot B601-DM](adapters/seeed_arm/README.md) expone el estado del puente USB-CAN y telemetría Damiao por MCP. Permite escuchar el bus o solicitar telemetría con MotorBridge.

No implementar manipulación libre ni comandos directos de motores como parte de esta primera entrega.

## 14. Interfaz de producto

Una única página clara, útil para operar y para explicar la demo. Evitar convertirla en un panel de logs como vista principal.

### Vista principal

- **Misión:** petición, estado y progreso `0/3` a `3/3`.
- **Vistas:** frontal, lateral y posterior, cada una con su fotografía real o indicación de pendiente.
- **Cuerpo disponible:** tarjetas de dispositivos, capacidades y estado online/offline.
- **Siguiente paso:** última instrucción o nota breve del agente.
- **Interacción humana:** petición vigente y opciones seleccionables.
- **Cronología corta:** conexión de dispositivo, captura, vista verificada, cambio de plan y aprobación.

La etiqueta `SIMULATED` permanece visible en toda misión de simulación y en los proveedores/evidencias correspondientes. Una imagen almacenada se presenta como captura con fecha, no como vídeo en directo. Mostrar cuándo ocurrió la última llamada del agente; no deducir que sigue ejecutándose sólo porque el servidor esté activo.

La vista técnica secundaria puede enseñar `device_id`, época, operación, latencia, errores y detalles de validación. Los datos técnicos no deben ocupar el recorrido principal del jurado.

### API de interfaz

| Ruta | Uso |
| --- | --- |
| `GET /healthz` | Salud del proceso y versión de esquema, sin secretos ni inventario privado. |
| `GET /api/operator/state` | Snapshot de dispositivos (con esquemas, transporte y recursos ocupados), estado articular de cada brazo, última misión, últimas 80 operaciones con quién las pidió, eventos (`after_event_id`), voz y etapas de discovery. |
| `GET /api/operator/stream` | SSE: un mensaje `change` por cada lote de eventos del journal y keepalive cada 10 s. Admite `after_event_id`. |
| `GET /api/operator/evidence/{evidence_id}` | Bytes de una imagen con autorización de operador. |
| `POST /api/operator/control` | `create`, `pause`, `resume`, `cancel`, `request_approval` (con `device_id`) o `note`, con clave idempotente. |
| `POST /api/operator/invoke` | Ejecuta a mano una capacidad (`device_id`, `capability`, `arguments`, `idempotency_key`). Abre una misión de consola si no hay ninguna abierta. Un `mission.create` de MCP cancela esa misión de consola con motivo `superseded_by_agent`. |
| `POST /api/console/login` | Cambia el código de un solo uso de `physical-os demo` (`{"code"}`) por el token de operador. Caduca a los dos minutos. Solo loopback. |
| `POST /api/discovery/report` | Etapa de discovery solo para mostrar: `connected`, `identified`, `deploying`, `deployed`, `registered`, `capabilities`, `unknown`, `error` o `disconnected`. Solo loopback. |

Las rutas `/api/operator/*` exigen el token de operador desde loopback. Las acciones manuales pasan por `Missions.execute` con el cliente `operator`, con las mismas validaciones, idempotencia y reservas que MCP. La consola etiqueta cada operación como `agent` (MCP), `voice` (clave MCP con prefijo `voice:`), `operator` o `system`. Los eventos `discovery.*` y `voice.*` se guardan en el journal y no aparecen en `physical_status` de una misión. El [README de la consola](src/physical_os/operator_assets/README.md) describe la pantalla.

Las respuestas humanas usan el endpoint de interacción de la sección 10, también para `operator-ui`. No crear una segunda lógica de aprobación dentro del frontend. La web sólo presenta lo que devuelve el backend.

Polling de estado cada segundo es suficiente para P0. El navegador utiliza `fetch` con autorización; para mostrar una imagen protegida obtiene sus bytes y crea una URL de objeto local. La ficha protegida se presenta dentro de esa interfaz o se carga mediante `fetch` autorizado; un enlace directo no aporta el Bearer requerido. No incrustar credenciales en URLs. SSE o WebSocket de interfaz quedan como mejora, no como requisito.

## 15. Persistencia, recuperación y acceso

### 15.1 SQLite y archivos

Tablas mínimas: `devices`, `missions`, `operations`, `evidences`, `mission_views`, `interactions`, `events` e `idempotency_keys`. Las propiedades y payloads pequeños pueden guardarse como JSON. Las imágenes se almacenan en archivos, no como base64 dentro de la base de datos.

Restricciones importantes:

- `mission_views`: clave única `(mission_id, view)` y referencia a evidencia existente.
- Una evidencia no puede ser el resultado aceptado de dos vistas de la misma misión.
- Clave idempotente única por cliente lógico; guardar hash de argumentos y resultado/ID.
- Identidad de frame única por `(device_id, boot_id, connection_epoch, frame_seq)`.
- Toda transición de estado, aceptación de vista y evento correspondiente se confirma en una transacción.
- No mantener transacciones abiertas durante llamadas de red, espera humana o long polling MCP.

Activar claves externas y usar escrituras breves; un lock de escritura del proceso es suficiente. Ejecutar la detección de imágenes fuera del bucle asíncrono que atiende heartbeats. Al arrancar, crear/migrar explícitamente el esquema con una versión; no resetear la base de datos si encuentra datos existentes.

Definir handlers de negocio MCP/HTTP como `async def` y mantener las operaciones SQLite en el hilo propietario de la conexión, bajo el lock indicado. Enviar al worker sólo trabajo de imagen/hash que no acceda a esa conexión; confirmar la transacción al regresar. No compartir accidentalmente una conexión `sqlite3` con los hilos usados para detección o handlers síncronos.

### 15.2 Reinicio

Al iniciar el runtime:

1. Cargar misiones, vistas y evidencias persistidas.
2. Marcar los dispositivos como offline y exigir nuevo registro; conservar sus contadores de época.
3. Marcar operaciones despachadas sin resultado como `unknown`.
4. Cerrar operaciones no despachadas con error `runtime_restarted_before_dispatch`.
5. Invalidar interacciones pendientes y conservarlas en el historial.
6. Pasar una misión no terminal a `paused` con razón `runtime_restarted`.
7. Comprobar la presencia de los archivos que sostienen las vistas aceptadas.

Tras reanudar, el agente consulta estado y decide lo que falta. No se repiten acciones físicas automáticamente. Un cliente MCP que se desconecta sin reiniciar el runtime no dispara este procedimiento ni pausa por sí mismo la misión.

### 15.3 Autenticación mínima para el montaje

La aplicación tiene tres tipos de credencial distintos:

- **MCP:** OpenClaw puede consultar y solicitar acciones mediante las tres herramientas.
- **Operador:** la interfaz puede responder interacciones y controlar la misión.
- **Dispositivo:** cada token sólo registra su identidad, recibe sus comandos y envía sus resultados.

Guardar tokens aleatorios en archivos locales excluidos de Git. No incluirlos en imágenes, logs, argumentos visibles, fixtures ni capturas de la demo. Las credenciales de un dispositivo no permiten llamar al MCP ni responder por otro aparato.

Un solo listener puede servir la aplicación. En simulación se enlaza a `127.0.0.1`; para conectar hardware se permite `--host 0.0.0.0`. Incluso en ese modo, middleware propio restringe `/mcp` y `/api/operator/*` a clientes de loopback y su rol autorizado. Las rutas `/v1/devices/*` admiten la LAN con token de dispositivo; las peticiones del rol operador por esas rutas siguen exigiendo loopback.

La primera carga de `/` y sus archivos HTML/CSS/JS se permite desde loopback sin token y no contiene datos privados. Esa pantalla pide el token del operador y lo conserva sólo en memoria. Todos los accesos posteriores a datos, imágenes, control y al dispositivo virtual requieren autorización. No incrustar el token en el HTML inicial.

Validar la dirección real del cliente y no confiar en cabeceras `X-Forwarded-For` enviadas por la LAN. No hay proxy inverso en P0. Mantener la protección de Host/Origin del SDK MCP para localhost. La interfaz mantiene su token sólo en memoria durante la sesión.

Esta separación limita nuestra API; no proporciona aislamiento frente a un proceso con control completo del portátil. El protocolo HTTP de dispositivos está pensado para la LAN del montaje. Un despliegue expuesto o de producción requiere revisar autenticación y transporte, fuera de P0.

## 16. Configuración y arranque reproducible

**Los comandos `physical-os` de esta sección son el contrato de CLI que hay que implementar.** No ejecutar instrucciones de arranque como si el código ya existiese en un repositorio que sólo contiene este archivo.

### 16.1 Variables

| Variable | Uso / valor inicial |
| --- | --- |
| `PHYSICAL_OS_HOST` | `127.0.0.1`; sobrescribible con `--host`. |
| `PHYSICAL_OS_PORT` | `8000`. |
| `PHYSICAL_OS_DATA_DIR` | `./data`; resolver a una ruta local absoluta. |
| `PHYSICAL_OS_PROFILE` | `simulation` o `physical`. |
| `PHYSICAL_OS_MCP_TOKEN` | Token del agente, generado localmente. |
| `PHYSICAL_OS_OPERATOR_TOKEN` | Token diferente para la interfaz. |
| `PHYSICAL_OS_DEVICE_CREDENTIALS_FILE` | Archivo local con identidades, tokens y capacidades permitidas. |
| `PHYSICAL_OS_HEARTBEAT_MS` | `2000`. |
| `PHYSICAL_OS_OFFLINE_MS` | `8000`. |
| `PHYSICAL_OS_POLL_MS` | `500`. |
| `PHYSICAL_OS_CAPTURE_TIMEOUT_MS` | `20000`. |
| `PHYSICAL_OS_DISPLAY_TIMEOUT_MS` | `5000`. |
| `PHYSICAL_OS_INTERACTION_TIMEOUT_MS` | `120000`. |
| `PHYSICAL_OS_MAX_IMAGE_BYTES` | `2097152`. |

Configuración de cada dispositivo: `PHYSICAL_OS_DEVICE_URL`, `PHYSICAL_OS_DEVICE_ID`, `PHYSICAL_OS_DEVICE_TOKEN` y credenciales Wi-Fi cuando correspondan. Una URL de ejemplo sería `http://192.168.1.50:8000`; sustituirla por la IP real. **`localhost` dentro de un dispositivo apunta al propio dispositivo**, no al Mac.

El comando `init` debe generar configuración y tokens de desarrollo sin sobreescribir los existentes. Crear identidades físicas `pinecone-01` y `m5-01`, e identidades distintas para simuladores. El archivo local de credenciales asigna `simulated`, `virtual` y capacidades permitidas; no confiar en esos campos aportados por un cliente.

### 16.2 Comandos objetivo

Después de implementar `pyproject.toml` y la CLI:

```bash
uv sync --group dev
uv run physical-os init
uv run physical-os fixtures generate
uv run physical-os serve --profile simulation
```

`uv run physical-os` sin subcomando equivale a `serve` con el perfil configurado e indica la URL de la consola (`http://127.0.0.1:8000/`). `uv run physical-os token` imprime el token de operador para iniciar sesión en ella.

El modo de simulación inicia dos proveedores configurables de imágenes de fixture. Permite controlar su aparición y desaparición desde una sección de desarrollo identificada como simulación. No debe fingir por su cuenta una secuencia de decisiones del agente.

Arranque físico:

```bash
uv run physical-os serve --profile physical --host 0.0.0.0
```

En modo físico no se crean cámaras simuladas automáticamente. Si no hay hardware, se muestra un catálogo vacío de cámaras y un bloqueo explícito.

Como alternativa al arranque manual en el Mac, prepara `discovery/.env` y ejecuta `uv run python -m discovery.service install`. El servicio de usuario inicia Physical OS y discovery juntos. La [guía de descubrimiento](discovery/README.md) describe el estado, los logs y la desinstalación.

Comandos de validación que deberá proporcionar el repositorio:

```bash
uv run pytest
uv run physical-os doctor
```

`doctor` comprueba base de datos, directorios, versiones, configuración y disponibilidad declarada. Antes de una demo, `uv run physical-os preflight` (o `scripts/preflight.sh`) comprueba el servidor en marcha, la consola, MCP, los dispositivos, discovery, OpenClaw, ModelBest y el audio, e indica qué hacer ante cada fallo. `serve` y `demo` se niegan a arrancar si otro proceso ya escucha en el puerto. No debe iniciar capturas o mover hardware por sorpresa. Las pruebas físicas se ejecutan con una misión explícita.

### Desarrollo sin hardware

Desde la raíz, arranca el servidor real y el simulador interactivo en loopback.

```sh
uv sync --locked --group dev
uv run python -m adapters.sim
```

Conecta el cliente MCP a la URL y usa el archivo de token que anuncia el comando. La consola se abre en la misma URL, `/`, con el token del archivo `operator-token` que también anuncia. En la terminal del simulador, tras capturar la frontal con `pinecone-01`, incorpora la segunda cámara con `plug pinecone-02` para capturar la lateral. Después usa `unplug pinecone-01` y `view pinecone-02 back` para ensayar la pérdida de la primera cámara y capturar la posterior con la segunda. Teclea `approve` o `reject` cuando aparezca la solicitud en `stick-01`. El servidor marca estas identidades y sus JPEG como simulados. Su evidencia sólo cuenta en misiones de simulación. El [README del simulador](adapters/sim/README.md) incluye el recorrido completo.

### Consola en vivo para la demo

Sin hardware, un solo comando arranca el servidor, el simulador y la consola con la sesión ya iniciada:

```sh
uv run python -m adapters.seeed_arm.sdk_setup   # una vez: SDK DM fijado en ~/.cache/physical-os
uv run physical-os demo                         # --port, --meshcat, --no-browser
```

El navegador recibe un código de un solo uso en el fragmento de la URL, que caduca a los dos minutos, y lo cambia por el token de operador. El brazo `rebot-arm-01` es el adaptador `adapters/seeed_arm` con el modelo cinemático DM y sus 17 capacidades, incluida la biblioteca de gestos. Sin el SDK, la demo arranca sin el brazo y lo indica en la terminal.

Con hardware, `uv run physical-os` sirve MCP, la API de dispositivos y la consola en `http://127.0.0.1:8000/`. Pega el token de `uv run physical-os token`. La pantalla muestra cada dispositivo con estado, época, transporte, datos y todas sus capacidades, el registro de acciones con resultados (fotos, cajas de detección, texto OCR, articulaciones), el brazo reBot sobre el URDF oficial animado con la telemetría del heartbeat, la transcripción de voz y la aprobación humana. Cada capacidad tiene un botón para lanzarla a mano. Las acciones manuales abren una misión de consola; cuando OpenClaw crea su misión, el servidor cancela esa sesión de consola (`superseded_by_agent`) en lugar de responder `MISSION_BUSY`. [Guía de la consola](src/physical_os/operator_assets/README.md)

### Aprender un dispositivo USB desconocido

Abre en OpenClaw el workspace de PhysicalOS e invoca `/learn-unknown-device discovery/.state/unknown/<informe>.json`. La skill usa el informe de discovery para identificar el dispositivo, preparar un manifiesto y probar un adaptador con el servidor. Cuando la autoprueba implique cambiar el dispositivo, solicita confirmación en una interacción de PhysicalOS. Consulta la instalación y ejecuta el ensayo sin USB con `uv run pytest -q tests/test_learn_unknown_device.py`. [Guía de la skill](skills/learn-unknown-device/README.md)

### Skills de OpenClaw

`openclaw skills install ./skills/physical-os` y `openclaw skills install ./skills/learn-unknown-device` instalan las dos skills del repo. `physical-os` enseña al agente a usar el cuerpo por MCP; `learn-unknown-device` aprende un USB nuevo. [Guía de las skills](skills/README.md) · [Guion de la demo](DEMO.md)

### reBot Arm B601-DM

Discovery reconoce y lanza los adaptadores del seguidor, del líder reBot Arm 102 y de la cámara USB de muñeca mediante manifiestos independientes. Ambos brazos declaran `arm.state.v1` para leer posiciones y la cámara publica `vision.capture.v1`. El seguidor incluye un perfil de movimiento supervisado y retorno a la referencia local de la base. [Emparejamiento, autoprueba y llamadas MCP](adapters/seeed_arm/README.md#integración-por-discovery)

El perfil opcional del SDK de Seeed añade movimiento cartesiano, home de seis ejes y agarre de una pieza en una posición local verificada mediante una sola operación MCP. [Perfil continuo del seguidor](adapters/seeed_arm/README.md#perfil-continuo-con-el-sdk-de-seeed)

### 16.3 Configuración OpenClaw

OpenClaw admite servidores en `mcp.servers`. La configuración de referencia es:

```json
{
  "mcp": {
    "servers": {
      "physical_os": {
        "url": "http://127.0.0.1:8000/mcp",
        "transport": "streamable-http",
        "enabled": true,
        "connectionTimeoutMs": 5000,
        "requestTimeoutMs": 30000,
        "headers": {
          "Authorization": "Bearer ${PHYSICAL_OS_MCP_TOKEN}"
        },
        "toolFilter": {
          "include": ["physical_list", "physical_execute", "physical_status", "physical_when"]
        }
      }
    }
  }
}
```

Proporcionar el secreto al proceso Gateway mediante el mecanismo de configuración admitido; cargar `.env` en nuestro servidor no lo carga automáticamente en OpenClaw. Mantener la configuración previa del usuario y añadir únicamente esta entrada. Aplicar los controles de herramientas del host y comprobar la versión instalada. [S1][S2]

Comprobación real:

```bash
openclaw mcp doctor physical_os --probe
```

La prueba debe listar las tres herramientas y ejecutar una lectura. Después hacer una captura real y comprobar que el modelo recibe el bloque de imagen, no sólo una URL. Registrar versión de OpenClaw, proveedor/modelo elegido y versión del SDK con los que funciona el recorrido.

### 16.4 Integración ASGI de MCP

Usar el SDK oficial para el transporte; no implementar JSON-RPC a mano. Construir `streamable_http_app()` antes de utilizar su gestor de sesiones y entrar en `mcp.session_manager.run()` dentro del `lifespan` de la aplicación anfitriona. Las rutas de nuestra API deben quedar accesibles antes del mount general. Comprobar que la ruta final es `/mcp`, no `/mcp/mcp`. Estas condiciones están documentadas para el SDK 2.x. [S13]

Nuestra autenticación debe cubrir las rutas que correspondan; una ruta HTTP personalizada no hereda automáticamente las garantías que imaginemos del MCP. Mantener todas las llamadas de negocio bajo los servicios compartidos.

### 16.5 Red y montaje

Verificar primero que M5 y Pinecone alcanzan el portátil. M5 necesita una red compatible con 2,4 GHz. Un portal cautivo o aislamiento entre clientes puede bloquear los dispositivos aunque el portátil tenga Internet. Comprobar también permisos de red local/firewall del Mac. La comunicación con dispositivos es local; el proveedor del modelo de OpenClaw puede requerir Internet.

Si se usa hotspot o router propio, probar conectividad entre los tres equipos. USB serie para M5 puede ser un fallback explícito de transporte, conservando los mismos contratos internos. No incluirlo en P0 si el camino Wi-Fi funciona.

## 17. Plan de implementación por entregables

Trabajar en cortes pequeños que produzcan un recorrido comprobable. Las pruebas de hardware y el servidor MCP mínimo pueden avanzar en paralelo. Las demás fases dependen de sus contratos anteriores.

### M0 — Resolver accesos y compatibilidad

- Captura real de Pinecone que se decodifique en el portátil.
- Captura real M5, conversión RGB565 a JPEG y envío con Wi-Fi activo.
- Detección de los tres marcadores con ambas cámaras.
- Servidor MCP mínimo que OpenClaw liste y pueda invocar.
- Resultado de imagen visible para el modelo configurado.

**Salida:** versiones y accesos comprobados, más un JPEG de cada cámara para diagnóstico local. Si falta hardware, continuar el núcleo con simuladores y registrar exactamente qué comprobación sigue bloqueada.

### M1 — Contratos, registro y persistencia

- Crear proyecto, configuración, SQLite y estructuras de datos.
- Implementar registro, época persistente, salud, heartbeat y estado offline.
- Implementar operaciones e idempotencia antes de añadir lógica de misión compleja.
- Conectar dos clientes simulados y observar altas/bajas.

**Salida:** inventario correcto, comandos y resultados tipados, recuperación básica tras reinicio.

### M2 — Misión y verificación

- Crear `document_three_views` y fixture `three_faces_v1`.
- Guardar JPEG y verificar marcadores en el servidor.
- Implementar progreso por vistas distintas y la ficha local.
- Implementar interacciones y aprobación ligada a revisión/presentación.

**Salida:** misión completa simulada, con evidencia rotulada y reglas de éxito reales.

### M3 — OpenClaw y ejecución adaptativa

- Implementar las tres herramientas completas y la guía de agente.
- Devolver snapshots, eventos y bloques de imagen MCP.
- Hacer que OpenClaw elija cámaras e instrucciones, sin un planificador oculto.
- Incorporar el segundo proveedor y comprobar que la elección responde a su resultado.

**Salida:** recorrido adaptativo con un cliente OpenClaw real, inicialmente sobre dispositivos de desarrollo.

### M4 — Sustituir adaptadores por hardware

- Añadir registro/poll/upload de Pinecone.
- Completar cámara, pantalla y táctil en M5.
- Confirmar que no cambian los nombres de herramientas ni las reglas de misión.
- Mantener responsive la pantalla del M5 mientras hay capturas o esperas humanas.
- Comprobar el despliegue al conectar el hardware en macOS y la pérdida de presencia por heartbeat al retirar el USB.

**Salida:** tres vistas obtenidas de hardware y aprobación humana registrada.

### M5 — Continuidad y recuperación

- Incorporar M5 durante la tarea.
- Obtener una vista pendiente antes de cancelar una instrucción obsoleta.
- Retirar Pinecone entre capturas y terminar con M5.
- Verificar desconexión durante una operación y estado `unknown` sin repetición automática.
- Reiniciar runtime y reanudar con evidencias conservadas.

**Salida:** las propiedades que justifican Physical OS quedan demostradas.

### M6 — Preparar la presentación

- Pulir la vista principal y separar diagnóstico técnico.
- Preparar marcadores, encuadres, alimentación y pasos de la demo.
- Repetir el recorrido completo para localizar dependencia de un estado accidental.
- Registrar limitaciones y resultados reales de validación.
- Añadir Lamp sólo si P0 ya está cerrado.

**Salida:** una demo comprensible, reproducible y fiel a lo implementado.

Si sois varias personas, repartir núcleo/MCP, hardware e interfaz/verificación. La integración usa los contratos de este archivo; no desarrollar protocolos diferentes en paralelo.

## 18. Pruebas y definición de terminado

### 18.1 Pruebas automatizadas necesarias

| Caso | Resultado esperado |
| --- | --- |
| Marcador frontal válido | Se acepta `front` y el progreso es `1/3`. |
| Repetición frontal | La captura se registra y el progreso sigue en `1/3`. |
| Marcador ajeno o ausente | No se acepta la vista solicitada. |
| JPEG corrupto o tamaño excesivo | Error claro; ninguna evidencia válida ni progreso. |
| Evidencia simulada en misión física | Rechazo para verificación, sin elevar el contador. |
| Nueva cámara sin foto | Cambia inventario, no progreso. |
| Sesión vieja envía imagen o toque | `STALE_SESSION` o `STALE_INTERACTION`; no modifica misión. |
| Misma clave idempotente | Devuelve la operación existente; otros argumentos dan conflicto. |
| Caída después del despacho | `unknown`; no se vuelve a entregar automáticamente. |
| Dispositivo deja de responder | Queda offline y no es elegible para trabajo nuevo. |
| Resultado tardío de sesión vigente | Reconciliación registrada según las reglas de misión. |
| Aprobación prematura o revisión antigua | No completa la misión. |
| Prompt pendiente en M5 | Su recurso cámara sigue disponible. |
| Reinicio del runtime | Evidencias intactas, misión pausada, sesiones renovadas. |
| Cliente MCP real por HTTP | Lista e invoca las tres herramientas; imagen y estado se deserializan. |

Usar reloj controlable para expiraciones en pruebas unitarias, sin sleeps largos. Las imágenes sintéticas de test deben generarse o identificarse como fixtures. No es necesario añadir tests que sólo repitan nombres de funciones; probar comportamientos y condiciones de recuperación.

### 18.2 Ensayo físico de aceptación

- [ ] Pinecone y CoreS3-Lite reales, con las versiones anotadas.
- [ ] OpenClaw conectado mediante MCP y tomando las decisiones.
- [ ] Captura frontal comprobada; repetirla no añade una vista.
- [ ] M5 incorporado durante la misma misión y utilizado para una nueva vista.
- [ ] Cancelación de la instrucción humana antigua sólo después de validar la nueva captura.
- [ ] Pinecone retirada entre capturas; el progreso se conserva.
- [ ] Última vista conseguida con el proveedor restante.
- [ ] Tres imágenes reales visibles y asociadas a sus operaciones/dispositivos.
- [ ] Aprobación por toque o clic real, asociada al resultado vigente.
- [ ] Estado final `completed` y ficha accesible.
- [ ] Al menos una prueba de reinicio con recuperación del progreso.
- [ ] Simuladores y atajos de desarrollo ausentes del recorrido físico presentado.

Medir tiempos de registro, captura, verificación y respuesta del modelo; registrar los observados. No anunciar cifras de rendimiento garantizadas antes de medirlas. Cumplir una prueba con datos simulados no completa la casilla de hardware correspondiente.

## 19. Riesgos concretos y decisiones de recorte

| Incertidumbre | Comprobación inicial | Respuesta si falla |
| --- | --- | --- |
| Acceso de desarrollo a Pinecone | Ejecutar captura y exportar JPEG. | Pedir soporte presencial; desarrollar el contrato con un adaptador local identificado. |
| Cámara M5 con Wi-Fi y conversión | Captura a baja resolución con memoria controlada. | Resolver buffer/alimentación/versión; declarar variante si se usa segunda Pinecone. |
| Red compartida | HTTP desde ambos dispositivos al Mac. | Cambiar a una LAN que permita comunicación; probar antes de seguir con UI. |
| Modelo no recibe imágenes MCP | Solicitar una observación real y comprobar el contenido recibido. | Corregir formato o seleccionar una configuración con visión disponible; documentar la probada. |
| Marcadores pequeños o reflejos | Detectar los tres en ambas cámaras. | Ajustar tamaño, distancia y soporte antes de añadir más software. |
| Latencia del agente | Medir el recorrido completo. | Reducir llamadas redundantes y datos enviados; mantener verificación del servidor. |
| Agent run termina antes de un evento | Mostrar actividad y continuar misión por ID. | Reanudar explícitamente; no fingir que MCP despierta turnos. |
| No hay Lamp o brazo | P0 funciona con cámaras e interfaces. | Mantener la demo central; eliminar la ampliación. |

Orden de recorte si falta tiempo: robot, Lamp, segunda app, exportaciones extra y animaciones. Conservar evidencia, estado de misión, disponibilidad y adaptación real: son la contribución central.

## 20. Instrucciones para comenzar desde este único archivo

Para un agente de programación o una persona que reciba el repositorio vacío salvo este README:

1. Leer el documento completo y tomar P0 y sus contratos como especificación inicial.
2. Crear el esqueleto mínimo y fijar las dependencias; no empezar diseñando un framework general.
3. Hacer las pruebas M0 accesibles en el entorno. Separar lo comprobado de lo pendiente de hardware.
4. Implementar M1–M3 con adaptadores simulados identificados, mientras se valida el acceso a los aparatos.
5. Integrar Pinecone y M5 sin alterar la interfaz MCP de la aplicación.
6. Resolver los casos de pérdida de sesión, evidencia y aprobación antes del acabado visual.
7. Ejecutar las pruebas relevantes y el recorrido de aceptación, registrando resultados reales.
8. Actualizar este README con comandos ya implementados, versiones probadas y limitaciones. Conservar el resto del contexto para que siga siendo el punto de entrada del proyecto.

Las decisiones rutinarias de estructura o librerías auxiliares pueden resolverse dentro de este alcance. Si una API externa difiere de lo documentado, consultar la fuente oficial y registrar la adaptación; no simular su comportamiento y presentarlo como integración física.

### Registro inicial de comprobaciones

| Elemento | Situación al redactar esta especificación |
| --- | --- |
| Visión, alcance y contratos propios | Definidos en este archivo. |
| OpenClaw como cliente MCP | Documentado oficialmente; falta ensayo en el equipo del proyecto. |
| SDK Python MCP 2.3.0 | Release y documentación revisadas; falta fijar instalación local y prueba conjunta. |
| PineaCam y MaixPy | Una unidad PineaCam física (`pinecone-02`) en `en9` fue detectada por USB, identificada por SSH y desplegada automáticamente. Se registró en un receptor de integración §10 en el Mac, pasó la autoprueba JPEG y confirmó `vision.capture.v1=ready` por heartbeat. El demonio registró la retirada del cable. En ese ensayo, IOKit todavía no enumeraba la cámara al volver a enchufarla. |
| StickS3 y descubrimiento macOS | El dispositivo físico `StickS3_UiFlow2_` (`303a:832b`) en `/dev/cu.usbmodem2101` se identificó por REPL, se desplegó por USB y se registró por Wi-Fi en un receptor de integración §10. El receptor confirmó el heartbeat con `ui.display.v1`, `ui.prompt.v1` y `ui.clear.v1` en estado `ready`. |
| CoreS3-Lite y JPEG por software | Hardware y formatos documentados; firmware del proyecto por implementar. |
| Reconocimiento de los marcadores | Algoritmo documentado; montaje y fotografías reales pendientes. |
| Código y pruebas de Physical OS | Aún no implementados en el momento de crear este README. |
| Demo física y rendimiento | Pendientes de implementación y ensayo. |

## 21. Fuentes técnicas y contexto

Documentación consultada el 4 de diciembre de 2026. Estos enlaces respaldan las capacidades externas; los nombres de herramientas, contratos, endpoints, estados, políticas y límites de Physical OS son decisiones de diseño de este documento. No asumir que una versión instalada coincide con la documentación más reciente: registrar la combinación que se pruebe.

| Ref. | Fuente | Para qué sirve |
| --- | --- | --- |
| [S1] | OpenClaw — Connect MCP servers | Conexión nativa, configuración y comprobación con doctor. |
| [S2] | OpenClaw — Configuration: MCP, skills and plugins | Transportes, cabeceras y configuración del servidor MCP. |
| [S3] | Dimensional — dimOS | Infraestructura y capacidades de robótica/MCP reutilizables. |
| [S4] | lampOS — Bridge wire protocol | Servicios, eventos, WebSocket y semántica de finalización. |
| [S5] | OpenBMB — Pinecone CAM | Capacidades del dispositivo y entorno de desarrollo. |
| [S6] | Sipeed — MaixPy camera | Acceso y configuración de cámara. |
| [S7] | Sipeed — MaixPy JPEG streaming | Conversión a JPEG y transferencia de imágenes. |
| [S8] | M5Stack — CoreS3-Lite | Modelo, cámara, pantalla, red y pinout. |
| [S9] | Espressif — esp32-camera | Sensores, formatos, buffers y conversión. |
| [S10] | M5Stack — M5CoreS3 | Aviso de deprecación y referencias a M5Unified/M5GFX. |
| [S11] | OpenCV — ArUco detection | Diccionarios, generación y detección de marcadores. |
| [S12] | MCP Python SDK — release 2.3.0 | Baseline elegido para el servidor. |
| [S13] | MCP Python SDK — ASGI | Montaje, lifespan y rutas del servidor. |
| [S14] | OpenCV Python packaging | Selección de una única variante del paquete. |
| [S15] | MCP specification — tools | Resultados de herramientas y contenido de imagen. |
| [S16] | M5Stack — GC0308 reference implementation | Ejemplo de inicialización y formato de cámara. |

La disponibilidad, préstamo de hardware y horario proceden del correo de aceptación de ClawHack facilitado al proyecto. Esa comunicación no garantiza exclusividad ni accesorios adicionales.

[S1]: https://docs.openclaw.ai/tools/mcp
[S2]: https://docs.openclaw.ai/gateway/config-extensions
[S3]: https://github.com/dimensionalOS/dimos
[S4]: https://github.com/autonomous-ai/lampOS/blob/lamp-voice/lampOS/dev/reference/wire.md
[S5]: https://openbmb.cn/docs/hardware/pineacam/introduction/
[S6]: https://wiki.sipeed.com/maixpy/doc/en/vision/camera.html
[S7]: https://wiki.sipeed.com/maixpy/doc/en/video/jpeg_streaming.html
[S8]: https://docs.m5stack.com/en/core/CoreS3-Lite
[S9]: https://github.com/espressif/esp32-camera
[S10]: https://github.com/m5stack/M5CoreS3
[S11]: https://docs.opencv.org/4.x/d5/dae/tutorial_aruco_detection.html
[S12]: https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.3.0
[S13]: https://py.sdk.modelcontextprotocol.io/run/asgi/
[S14]: https://github.com/opencv/opencv-python
[S15]: https://modelcontextprotocol.io/specification/latest/server/tools
[S16]: https://github.com/m5stack/M5CoreS3/blob/main/src/utility/GC0308.cpp


