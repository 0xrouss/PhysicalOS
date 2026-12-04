# M5Stack StickS3

El StickS3 muestra instrucciones y presenta decisiones de la misión a una persona. Publica `ui.display.v1`, `ui.prompt.v1` y `ui.clear.v1`. Usa **A** (central) para avanzar por el texto o cambiar la opción y **B** (lateral derecho) para enviarla. La selección se habilita cuando el servidor confirma la presentación. El botón izquierdo conserva su función de encendido.

Esta variante de la §3.3 usa MicroPython sobre el UIFlow2 2.5.5 que ya lleva la unidad. El proyecto se aloja en `firmware/m5_stick_s3/` y se carga desde USB con `mpremote`. Así se conserva el firmware y el lanzador actuales de la unidad. La captura corresponde a los adaptadores de cámara. [M5Stack StickS3](https://docs.m5stack.com/en/core/StickS3) · [API UIFlow2](https://uiflow-micropython.readthedocs.io/en/develop/controllers/sticks3.html)

## Preparación y pruebas

```sh
python3 -m venv .venv
.venv/bin/pip install mpremote==1.27.0
export MPREMOTE="$PWD/.venv/bin/mpremote"
python3 dev/smoke.py
```

Conecta el StickS3 mediante un cable USB-C de datos y usa `"$MPREMOTE" connect list` para obtener `PUERTO`. Esta prueba de pantalla y botones funciona sin Wi-Fi.

```sh
"$MPREMOTE" connect PUERTO resume + run dev/check_buttons.py
```

Copia `config.example.json` a `config.json` y rellena la red de 2,4 GHz, la URL HTTP del Mac en la LAN (incluido el puerto), el ID y su token de dispositivo. `config.json` está excluido de Git y el script lo copia por USB a la placa. Apunta la URL a un puerto libre para arrancar el simulador local.

```sh
dev/diagnose.sh PUERTO
```

Espera `DEV heartbeat OK` y `DEV displayed approval`, luego pulsa **B** con **Approve** seleccionado. El simulador debe imprimir `DEV response review approve`. Pulsa Ctrl-C para terminar el ensayo. Para conectarlo a Physical OS, configura la URL y el token de ese servidor y ejecuta `dev/deploy.sh PUERTO`.
