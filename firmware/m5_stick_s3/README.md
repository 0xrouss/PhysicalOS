# M5Stack StickS3

El StickS3 muestra instrucciones y presenta decisiones de la misión a una persona. Publica `ui.display.v1`, `ui.prompt.v1` y `ui.clear.v1`. Usa **A** (central) para avanzar por el texto o cambiar la opción y **B** (lateral derecho) para enviarla. La selección se habilita cuando el servidor confirma la presentación. El botón izquierdo conserva su función de encendido.

Esta variante de la §3.3 usa MicroPython sobre el UIFlow2 2.5.5 que ya lleva la unidad. El proyecto se aloja en `firmware/m5_stick_s3/` y se carga desde USB con `mpremote`. Así se conserva el firmware y el lanzador actuales de la unidad. La captura corresponde a los adaptadores de cámara. [M5Stack StickS3](https://docs.m5stack.com/en/core/StickS3) · [API UIFlow2](https://uiflow-micropython.readthedocs.io/en/develop/controllers/sticks3.html)

## Preparación y pruebas

Desde la raíz del repositorio, prueba el cliente HTTP del firmware en el servidor real con una pantalla simulada:

```sh
uv sync --group dev
uv run python firmware/m5_stick_s3/dev/smoke.py
```

La prueba cubre mensajes, confirmación y cancelación de un prompt, aprobación de tres vistas verificadas, rechazo de una respuesta de revisión antigua y renovación de época. Para ensayar desde una terminal con MCP y sin StickS3, usa [Desarrollo sin hardware](../../README.md#desarrollo-sin-hardware).

## Despliegue en StickS3

Conecta el StickS3 mediante un cable USB-C de datos y usa `uv run --with mpremote==1.27.0 mpremote connect list` para obtener `PUERTO`. Esta prueba de pantalla y botones funciona sin Wi-Fi:

```sh
uv run --with mpremote==1.27.0 mpremote connect PUERTO resume + run firmware/m5_stick_s3/dev/check_buttons.py
```

Provisiona `stick-01` en el archivo de dispositivos del servidor con su token propio, `simulated: false`, `virtual: false` y las tres capacidades de pantalla. `physical-os init` incluye esta identidad física. Copia `config.example.json` a `config.json` dentro de esta carpeta con permisos 0600. Rellena la red de 2,4 GHz, la URL HTTP del Mac en la LAN (incluido el puerto), el ID y su token. Deja `wifi_password` vacío si el punto de acceso es abierto. `config.json` está excluido de Git y el script lo copia por USB a la placa.

```sh
uv run physical-os serve --profile physical --host 0.0.0.0
```

En otra terminal:

```sh
uv run --with mpremote==1.27.0 sh firmware/m5_stick_s3/dev/deploy.sh PUERTO
```

Cuando aparezca `Registered stick-01 epoch …`, consulta el registro por MCP y envía un prompt desde una misión activa. Pulsa **B** para enviar la opción seleccionada y verifica el evento `interaction.responded` en `physical_status`.

## Verificación en la unidad física

En una prueba anterior, el StickS3 se registró por Wi-Fi con un receptor de prueba del Mac y confirmó el heartbeat, una instrucción, una petición, su cancelación y la pantalla de aprobación. La prueba USB ejecutó el dibujo de `Press A and B` y agotó la ventana sin registrar pulsaciones. Quedan pendientes la ejecución física con el servidor real y una respuesta HTTP originada por una pulsación física.

El transporte del adaptador es HTTP por Wi-Fi. Si una red de invitados bloquea el tráfico entre el StickS3 y el Mac, conecta ambos a una red de 2,4 GHz que permita comunicación entre clientes. Para registrarse por USB haría falta añadir un transporte serie en el StickS3 y un puente al servidor HTTP en el Mac.
