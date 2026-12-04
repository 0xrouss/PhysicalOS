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

El script deduce el extremo SSH a partir de la interfaz USB como indica Sipeed. Si hay varias interfaces o la IP difiere, pasa `--host <dirección-o-nombre-de-la-cámara>` o completa `PINECONE_SSH_HOST` en `.env`. SSH usa la verificación de host y la autenticación habituales. Para credenciales o acceso específicos de la imagen OpenBMB, consulta al soporte de la unidad.

El diagnóstico imprime kernel/OS/MaixPy y busca procesos con dispositivos de vídeo abiertos. Los descriptores AX son pistas y la inicialización de MaixPy comprueba el acceso real. Si hay conflicto, cierra la aplicación desde su UI o detén la ejecución desde MaixVision. El script guarda una sola imagen en `adapters/pinecone/pinecone-diagnostic.jpg` tras decodificarla con Pillow. Usa `--output <archivo-nuevo.jpg>` para repetir. [API de cámara](https://wiki.sipeed.com/maixpy/api/maix/camera.html) · [Conversión JPEG](https://wiki.sipeed.com/maixpy/doc/en/video/jpeg_streaming.html)

## M4 · Despliegue

Copia `.env.example` a `.env` en esta carpeta y limita sus permisos (`chmod 600 adapters/pinecone/.env`). Rellena `PHYSICAL_OS_DEVICE_URL` con la URL alcanzable **desde la cámara**. Usa la dirección del Mac en la LAN o en el enlace USB. Configura `PHYSICAL_OS_DEVICE_ID` y `PHYSICAL_OS_DEVICE_TOKEN` con la identidad física provisionada en el servidor. Si MaixPy usa otro intérprete, ajusta `PINECONE_REMOTE_PYTHON`.

```sh
python3 adapters/pinecone/deploy.py
```

El proceso corre en primer plano por SSH, con registros visibles. Pulsa Ctrl+C para pararlo. En el servidor, la capacidad aparece `unavailable` al arrancar y pasa a `ready` tras capturar y decodificar un JPEG en MaixPy. Tras un fallo de cámara, pasa a `unavailable` y se vuelve a comprobar. El heartbeat continúa durante captura y subida. Cada operación obtiene un JPEG nuevo y un `frame_seq`. Si la subida sufre un fallo transitorio, se intentan hasta tres envíos del mismo cuerpo, con pausas de 1 y 2 s. El servidor puede conciliar un resultado tardío de una sesión vigente.

## Prueba de desarrollo

```sh
adapters/pinecone/.venv/bin/python adapters/pinecone/dev/mock_server.py
```

El script arranca en loopback un simulador de §10 y lanza el adaptador con `dev/fixture-simulated.jpg`, rotulada **SIMULATED**. Utiliza una identidad simulada distinta y un token efímero. Prueba registro, salud, ACK, JPEG multipart, heartbeat durante subida, pérdida de respuesta tras almacenar la imagen, reenvío idéntico, comando duplicado, error de captura y renovación de época. La prueba del Mac terminó con `PASS: 3 ACKs, 2 JPEGs, 1 identical retry, 1 capture failure, epochs 1→2`. Las dos imágenes decodificaron a 640×480 y 26 376 bytes cada una. También se ensayaron el diagnóstico y el lanzamiento por SSH mediante sustitutos locales de SSH y MaixPy. La prueba de la unidad física debe confirmar acceso, versiones, captura y despliegue.

## Detalles por acordar con el núcleo

El §10 enumera el contenido del heartbeat y del error de captura sin fijar su JSON completo. Para la prueba, este cliente y el simulador usan `{boot_id, connection_epoch, capabilities}` en heartbeat y `{boot_id, connection_epoch, error: {code, message, retryable}}` en `/result`. Se propone documentar esas formas y el código `CAPTURE_FAILED` al integrar con el núcleo.
