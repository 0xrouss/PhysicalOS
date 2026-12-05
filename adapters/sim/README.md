# Simulador de hardware

Desde la raíz del repositorio:

```sh
uv sync --locked --group dev
uv run python -m adapters.sim
```

El comando arranca el servidor real en `http://127.0.0.1:8000/mcp`, con base de datos, archivos y credenciales temporales. La consola está en `http://127.0.0.1:8000/`; inicia sesión con el token del archivo `operator-token` que imprime el comando. `--open`, o `uv run physical-os demo`, abre la consola con la sesión ya iniciada. Usa `--port 8001` si el puerto está ocupado. El cliente MCP usa `Authorization: Bearer …` con el token del archivo que imprime el comando. El directorio temporal se elimina al salir con `quit` o Ctrl+C.

- `pinecone-01` empieza en `front` y `pinecone-02` en `side`, inicialmente desenchufada. `plug pinecone-02` la incorpora durante la misión. Ambas usan JPEG sintéticos de 640×480 generados con el fixture `three_faces_v1` y los marcadores ArUco 10, 11 y 12.
- `view pinecone-02 back` cambia lo que ve esa cámara. El comando de captura MCP no mueve el objeto.
- `unplug pinecone-01` para el tráfico de esa cámara. El servidor la declara offline tras 2,5 segundos. `plug pinecone-01` simula un nuevo arranque y obtiene otra época.
- `stick-01` imprime los mensajes y los prompts. Teclea `approve`, `reject` o `answer <choice_id>` para otros prompts. `status` muestra el estado local de los tres dispositivos.
- `rebot-arm-01` es el seguidor de [`adapters/seeed_arm`](../seeed_arm/README.md#simulación) con `SimulatedMotion`: Pinocchio, el URDF DM y las 17 capacidades de su contrato, incluidos los gestos. Necesita el SDK de Seeed fijado; instálalo una vez con `uv run python -m adapters.seeed_arm.sdk_setup` (en `~/.cache/physical-os`) o exporta `REBOT_SDK_ROOT` y `REBOT_SDK_PYTHON`. Sin SDK, el simulador arranca sin brazo y lo indica en la primera línea. `--meshcat` abre además la vista MeshCat y `--no-arm` lo omite. El heartbeat publica `properties.joints` de `arm.state.v1` y lo envía cada 0,1 s durante un movimiento, para que la consola anime el brazo. `plug rebot-arm-01` y `unplug rebot-arm-01` reinician su sesión con otra época.
- `plug` y `unplug` envían a la consola las mismas etapas que discovery (conectado, identificado, adaptador desplegado, registrado, capacidades, desconectado) para ensayar el momento plug and play.
- Ambas PineaCam simulan `vision.detect.v1` y `vision.ocr.v1` por MCP. Invócalas con `{"source":"frame"}` o con `{"source":"evidence","evidence_id":"…"}`. `physical_status` marca el resultado como simulado. Las órdenes locales `detect pinecone-02` y `ocr pinecone-02` imprimen los mismos ejemplos en la terminal.

## Recorrido MCP

1. Usa `physical_list` y confirma `pinecone-01` y `stick-01` con `simulated: true`.
2. Crea una misión con `physical_execute` y `action: mission.create`, `mode: simulation`, `template_id: document_three_views`, `fixture_id: three_faces_v1`, `goal_text` e `idempotency_key`.
3. Pide `vision.capture.v1` mediante `capability.invoke` con `target_view: front` y `verify_view: true` a `pinecone-01`. Incluye su `connection_epoch` y consulta `physical_status` hasta que el servidor acepte la vista.
4. Enchufa `pinecone-02` con `plug pinecone-02` y consulta `physical_list` para obtener su época. Captura `side` con ella. Desenchufa `pinecone-01` y espera a que deje de estar disponible. Cambia su vista a `back` en la terminal y vuelve a capturar. Usa una clave de idempotencia distinta para cada captura.
5. Pide `mission.request_approval` a `stick-01` y responde al prompt en la terminal. Consulta el estado de la misión hasta que aparezca `completed` al aprobar o `cancelled` al rechazar.

El servidor provisiona las tres identidades con `simulated: true`, marca sus capturas y limita el ensayo a una misión `simulation`. Para ejecutar la misma secuencia con un cliente MCP real y verificar las tres imágenes:

```sh
uv run pytest -q tests/test_sim_e2e.py
```
