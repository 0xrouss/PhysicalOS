# Adaptador PineaCam

## M0 · Una foto por USB

OpenBMB documenta PineaCam como una placa basada en MaixCAM2, compatible con MaixPy y MaixVision. Sipeed documenta el modo USB de red NCM/RNDIS y el acceso a la placa por SSH o MaixVision. En macOS, comprueba la interfaz USB en **Ajustes del Sistema → Red**. El puerto USB-C de datos se presenta como red. Para UART se requiere un adaptador aparte. [OpenBMB PineaCam](https://openbmb.cn/docs/hardware/pineacam/introduction/) · [MaixCAM2 USB](https://wiki.sipeed.com/maixpy/doc/en/README_MaixCAM2.html) · [SSH](https://wiki.sipeed.com/maixpy/doc/en/basic/linux_basic.html) · [UART](https://wiki.sipeed.com/maixpy/doc/en/peripheral/uart.html)

Desde la raíz del repositorio, prepara Python 3.9 o posterior y Pillow en el Mac.

```sh
python3 -m venv adapters/pinecone/.venv
adapters/pinecone/.venv/bin/python -m pip install Pillow
```

Enchufa la cámara con un cable USB-C de datos, espera a que arranque y vuelve al menú si está abierta una aplicación de cámara. Ejecuta el diagnóstico desde el Mac.

```sh
adapters/pinecone/.venv/bin/python adapters/pinecone/diagnose.py
```

El script deduce el extremo SSH de una única interfaz USB como indica Sipeed. Si hay varias, usa `--interface enX` con la interfaz que muestre `networksetup -listallhardwareports`, o guarda esa selección en `PINECONE_SSH_INTERFACE`. macOS vincula el socket a esa interfaz aunque varias cámaras anuncien la misma IP. Para conexión por hostname o IP conocida, usa `--host <hostname-o-IP>` o `PINECONE_SSH_HOST`. SSH conserva una clave por perfil identificado con `PHYSICAL_OS_DEVICE_ID`, incluso si sus direcciones cambian. Para credenciales o acceso específicos de OpenBMB, consulta al soporte de la unidad.

El diagnóstico imprime kernel/OS/MaixPy y busca procesos con dispositivos de vídeo abiertos. Los descriptores AX son pistas y la inicialización de MaixPy comprueba el acceso real. Si hay conflicto, cierra la aplicación desde su UI o detén la ejecución desde MaixVision. La cámara espera un segundo y descarta 15 frames antes de codificar un único JPEG. El script lo decodifica con Pillow y exige una luminancia media de 32/255 antes de guardarlo en `adapters/pinecone/pinecone-diagnostic.jpg`. Usa `--replace` para actualizar la foto o `--output <archivo-nuevo.jpg>` para conservarla. [API de cámara](https://wiki.sipeed.com/maixpy/api/maix/camera.html) · [Conversión JPEG](https://wiki.sipeed.com/maixpy/doc/en/video/jpeg_streaming.html)

## M4 · Despliegue

Copia `.env.example` a `.env` en esta carpeta y limita sus permisos (`chmod 600 adapters/pinecone/.env`). Rellena `PHYSICAL_OS_DEVICE_URL` con la URL alcanzable **desde la cámara**. Usa la dirección del Mac en la LAN o en el enlace USB. Configura `PHYSICAL_OS_DEVICE_ID` y `PHYSICAL_OS_DEVICE_TOKEN` con la identidad física provisionada en el servidor. Si MaixPy usa otro intérprete, ajusta `PINECONE_REMOTE_PYTHON`.

```sh
python3 adapters/pinecone/deploy.py
```

El proceso corre en primer plano por SSH, con registros visibles. Pulsa Ctrl+C para pararlo. En el servidor, la capacidad aparece `unavailable` al arrancar y pasa a `ready` tras capturar y decodificar un JPEG en MaixPy. Tras un fallo de cámara, pasa a `unavailable` y se vuelve a comprobar. El heartbeat continúa durante captura y subida. Cada operación obtiene un JPEG nuevo y un `frame_seq`. Si la subida sufre un fallo transitorio, se intentan hasta tres envíos del mismo cuerpo, con pausas de 1 y 2 s. El servidor puede conciliar un resultado tardío de una sesión vigente.

Si la interfaz de red USB no reaparece al volver a enchufar la PineaCam, apaga y enciende la cámara con el cable de datos conectado. Se comprobó que este paso restaura la enumeración del dispositivo USB `maixcam2` y permite a discovery abrir una nueva época con el mismo ID. [Prueba física de discovery](../../discovery/README.md#prueba-física)

## Detección y OCR local

Copia `capture.py`, `local_vision.py`, `manifest.py` y `manifest.json` a la misma carpeta de la PineaCam por el SSH verificado de su perfil. En esa carpeta, con el Python de MaixPy, ejecuta:

```sh
python3 local_vision.py detect /ruta/foto.jpg
python3 local_vision.py ocr /ruta/texto.jpg
```

Cada comando admite varios JPEG y reutiliza el modelo en un proceso separado. Si necesitas generar una imagen en la placa, ejecuta `python3 capture.py /tmp/foto.jpg` con la cámara libre. `manifest.json` documenta los modelos, dependencias y recursos. El adaptador ejecuta detección y OCR por MCP después de comprobar cada modelo con un JPEG de prueba. Invoca con `{"source":"frame"}` para una imagen nueva o con `{"source":"evidence","evidence_id":"…"}` para una captura de la misión.

En un ensayo anterior con la PineaCam 2 por USB y un receptor de prueba, YOLOv5s detectó tres personas y un autobús en 22,2 ms, y PP-OCR devolvió tres líneas en 94,2 ms, incluida `TEST 2026` con score 0,925. Los tiempos corresponden a inferencia, sin captura ni transporte. SmolVLM cargó los pesos y devolvió una descripción vacía. Este cambio de integración se verificó sin hardware.

## ModelBest desde el Mac

`modelbest.py` ofrece un cliente local para MiniCPM-V, MiniCPM-OCR y VoxCPM. `ModelBest.from_config()` lee `MODELBEST_API_KEY` del entorno o del archivo ignorado `.env` junto al cliente. Conserva la clave en el Mac. El paquete SSH de la cámara excluye la clave y el cliente.

```sh
adapters/pinecone/.venv/bin/python adapters/pinecone/dev/test_modelbest.py -v TestModelBest.test_request_shapes
```

La prueba comprueba los tres formatos de petición en local. Para ejercitar también las llamadas reales con material sintético, ejecuta el comando sin seleccionar el método y con la clave configurada.

## Demo con dos PineaCam

Esta variante de §3.3 usa la segunda PineaCam como cámara y mantiene M5 para la entrada física. Provisiona en el servidor dos identidades físicas con tokens distintos, por ejemplo `pinecone-01` y `pinecone-02`. Copia `.env.example` a `.env.pinecone-01` y `.env.pinecone-02`, aplica `chmod 600` y guarda en cada archivo el ID, token, etiqueta y `PINECONE_EXPECTED_ETH_MAC` de esa cámara. El diagnóstico imprime la MAC de `eth0`. Ambas unidades probadas comparten hostname y clave SSH de fábrica, pero tienen MAC distintas. El perfil comprueba la MAC antes de copiar, arrancar o capturar. Conserva cada ID si cambian los puertos USB o las direcciones.

Configura la Wi-Fi del evento en **Settings → WiFi Settings** de cada cámara, con el Mac en la misma red y acceso entre clientes. Guarda la IP Wi-Fi de cada cámara en su `PINECONE_START_HOST`. También puedes usar un hostname si es único en la red. Pon la misma URL LAN del servidor central en `PHYSICAL_OS_DEVICE_URL` de ambos perfiles. La red y su contraseña se configuran en el dispositivo. [Guía de conexión MaixCAM2](https://en.wiki.sipeed.com/maixpy/doc/en/README_MaixCAM2.html)

Conecta la primera cámara por USB de datos y copia el adaptador. Sustituye `enX` por la interfaz de la cámara que estás preparando.

```sh
python3 adapters/pinecone/deploy.py --interface enX --config adapters/pinecone/.env.pinecone-01
```

Al definir `PINECONE_START_HOST`, el despliegue copia por USB y abre el proceso en una sesión SSH nueva sobre Wi-Fi. Confirma que `pinecone-01` llega a `ready` en el servidor y que se mantiene al retirar el USB del Mac. Dale alimentación independiente durante el cambio. Repite en otro terminal con `.env.pinecone-02` y la interfaz USB actual. Conserva ambas sesiones Wi-Fi abiertas y confirma en el servidor que figuran dos IDs y dos capacidades `ready`.

## Vista en directo

`vision.preview.v1` (`{"seconds": 1–120}`, 60 por defecto) abre un único proceso `capture.py --stream 8` que mantiene la cámara abierta y escribe JPEG de 640×480 (calidad 80) con un prefijo de longitud. El adaptador sube cada frame con `POST /v1/devices/<id>/preview` (`Content-Type: image/jpeg`, su token y las cabeceras `X-Boot-Id` y `X-Connection-Epoch`), por el mismo canal HTTP que el resto de operaciones; no abre ningún puerto en la cámara. La respuesta `{"watching": false}` durante más de 5 s, el final del plazo o una sesión caducada cierran el proceso y liberan la cámara.

Mientras dura la vista, una captura o una detección/OCR sobre `frame` usa el último frame del stream (menos de 1 s) en lugar de reabrir la cámara. El servidor sólo guarda el último frame en memoria: la vista en directo nunca es evidencia. Si el servidor no acepta `vision.preview.v1`, el adaptador se registra sin ella y conserva captura e inferencia.

## Verificación

El adaptador usa el HTTP real de §10. Provisiona cada ID con un token propio, `simulated: false` y `virtual: false`. Añade `vision.detect.v1` y `vision.ocr.v1` junto a `vision.capture.v1` en el archivo local de dispositivos y reinicia el servidor si ya estaba en marcha. Si la identidad sólo autoriza captura, el adaptador vuelve a registrarse con ella. En un despliegue manual, puedes seleccionar una sola capacidad de inferencia en `PINECONE_INFERENCE`. Para una segunda cámara, añade `pinecone-02` explícitamente. Para ensayar sin hardware, sigue [Desarrollo sin hardware](../../README.md#desarrollo-sin-hardware).

La PineaCam física se probó por USB en Ubuntu 22.04 LTS aarch64, kernel 4.19.125 y MaixPy 4.12.6 (`maixcam2-2026-11-20-maixpy-v4.12.6`). El diagnóstico final guardó un JPEG de 640×480 y 20 177 bytes con luminancia media de 91/255. Tras el despliegue por SSH, un servidor de prueba en el Mac recibió el heartbeat durante la captura, un ACK y un JPEG físico de 640×480 y 54 312 bytes con `frame_seq=1`. El servidor de ese ensayo era un receptor de prueba.

En la prueba con dos PineaCam conectadas a la vez, macOS les asignó interfaces en subredes USB distintas. El servidor de prueba registró `pinecone-01` y `pinecone-02` a la vez, recibió heartbeats durante ambas capturas y decodificó dos JPEG de 640×480 (50 091 y 65 326 bytes). El diagnóstico con el perfil de la segunda cámara contra la interfaz de la primera se rechazó antes de capturar. La conexión simultánea por Wi-Fi queda pendiente de probar en la red del evento.

En el ensayo con el servidor real, el verificador necesitó una ventana de umbral adaptativo más amplia para reconocer el borde suave del ArUco 11 mostrado en una pantalla. Los marcadores siguen verificándose con `DICT_4X4_50` antes de contar una vista.
