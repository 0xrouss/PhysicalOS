# Descubrimiento USB y Wi-Fi de PhysicalOS en macOS

El demonio revisa el árbol USB de IOKit una vez por segundo. Asocia los descriptores a interfaces de red `enX`, puertos `/dev/cu.usbmodem*` y `/dev/cu.usbserial*`, o adjuntos `usb-<ubicación>` para periféricos como cámaras y puentes CAN. Distingue conexiones nuevas cuando macOS reutiliza un nombre. El log muestra conexión, identidad, despliegue, registro y capacidades. Al retirar el cable, el demonio registra la desconexión y cierra la sesión de despliegue. El servidor calcula la presencia con el heartbeat del §10.

## Arranque

1. Desde la raíz del repo, ejecuta `uv run physical-os init`. El archivo local de dispositivos contiene tokens distintos. Usa identidades con `simulated: false`, `virtual: false` y los nombres de las capacidades del adaptador. Para una PineaCam con inferencia, permite `vision.capture.v1`, `vision.detect.v1` y `vision.ocr.v1` en cada identidad.
2. Ejecuta `install -m 600 discovery/.env.example discovery/.env` la primera vez. Rellena las identidades y tokens en `discovery/.env`. El demonio busca los adaptadores en el checkout actual. Las variables `*_REPO` permiten apuntar a otros checkouts.
3. Desde una sesión de usuario de macOS, instala el LaunchAgent. Si ya arrancaste el servidor o discovery manualmente, termina esas instancias primero.

```sh
uv run python -m discovery.service install
uv run python -m discovery.service status
uv run python -m discovery.service uninstall
```

El agente se activa al instalarlo y en los siguientes inicios de sesión. Arranca Physical OS con el perfil físico y espera a `/healthz` antes de arrancar discovery. Mantiene ambos procesos juntos y reinicia el servicio si uno termina. Usa la configuración local del checkout, escucha por defecto en `0.0.0.0:8000` y admite `install --host DIRECCIÓN --port PUERTO`. Los dos procesos usan el mismo puerto. Los logs se guardan en `~/Library/Logs/PhysicalOS/stdout.log` y `stderr.log`. Tras desinstalar se conservan los logs y la configuración.

Para trabajar en primer plano, ejecuta `uv run physical-os serve --profile physical --host 0.0.0.0` y, en otra terminal, `uv run --with mpremote==1.27.0 python -m discovery`. Si cambias el puerto del servidor, usa `DISCOVERY_SERVER_PORT` en `discovery/.env` o `--server-port` en la CLI. Añade `--observe` para identificar sin desplegar.

### PineaCam

Guarda la MAC Linux de `eth0` para cada ID. El sondeo verifica la clave SSH previamente confiada y lee el hostname y la MAC por la interfaz USB. Los dos dispositivos probados anuncian el mismo descriptor USB y pueden compartir hostname y clave SSH de fábrica. El emparejamiento se hace por MAC. Si la IP USB cambia, usa un alias de sondeo previamente verificado en `known_hosts`. El despliegue upstream también necesita la clave verificada bajo el alias `physical-os-<device_id>`. El acceso puede usar la llave/agente de OpenSSH o la contraseña de `discovery/.env`.

El proceso llama a `adapters/pinecone/deploy.py --interface enX`, con la MAC y el hostname esperados. El adaptador envía el registro a la IPv4 del Mac en ese enlace USB. Su autoprueba captura y decodifica un JPEG. El demonio reutiliza el bloqueo del adaptador y conserva un proceso por identidad activa.

Si discovery se reinicia mientras el adaptador sigue en la cámara, `deploy.py` sale con 73 porque el bloqueo está ocupado. Discovery consulta `GET /api/discovery/devices/<id>` en el servidor local, solo por loopback. Con un heartbeat reciente adopta el adaptador como desplegado y no reintenta. Sin heartbeat, despliega con `--replace`, que detiene el adaptador colgado y arranca uno nuevo. Mientras el adaptador está adoptado, discovery revisa el heartbeat cada 10 s y lo reemplaza si deja de llegar.

### PineaCam por Wi-Fi

El mismo demonio busca por Wi-Fi las PineaCam con `WIFI_HOST` definido en su perfil. Conecta el Mac y las cámaras a la misma LAN IPv4 con comunicación directa entre clientes. Para cada cámara provisionada, conserva su token y la MAC de `eth0` y añade estos campos a `discovery/.env`.

```dotenv
DISCOVERY_DEVICE_PINECONE_01_WIFI_HOST=pineacam-equipo-01.local
DISCOVERY_DEVICE_PINECONE_01_WLAN0_MAC=02:00:00:00:00:01
```

Sustituye los valores por el nombre mDNS o la IPv4 de la cámara y su MAC de `wlan0`. Puedes leer la MAC con `cat /sys/class/net/wlan0/address` desde la consola de esa unidad o por un enlace USB ya verificado. Verifica su clave SSH bajo el alias `physical-os-<device_id>` y reinicia discovery para cargar el perfil.

Discovery comprueba por ARP que la dirección corresponde a la MAC de `wlan0` antes de abrir SSH. Verifica la clave SSH y lee la MAC de `eth0` antes de desplegar. La cámara registra y envía heartbeats a la IPv4 del Mac en la ruta hacia ella. El demonio mantiene un adaptador por identidad entre USB y Wi-Fi y vuelve a resolver el nombre al reconectar. Con `--observe` puedes confirmar el emparejamiento sin desplegar.

### StickS3

El comando anterior instala `mpremote==1.27.0` y su dependencia `pyserial` en el entorno de ejecución. Si usas un ejecutable fuera del PATH, fija `DISCOVERY_MPREMOTE` a su ruta absoluta. Usa una unidad con UIFlow2/MicroPython ya instalado y guarda el serial USB del informe para `stick-01`. El identificador USB de Espressif puede aparecer en otras placas, por lo que se pide ese emparejamiento antes de contactar el REPL. Un sondeo fijo lee `os.uname().machine` y confirma el módulo `M5`. La opción `mpremote resume` evita el soft reset inicial, aunque interrumpe la aplicación que esté usando el REPL. El demonio coordina el acceso con otras sesiones que usan `mkdir /tmp/sticks3-usb.lock`.

Configura la red Wi-Fi de 2,4 GHz y la IPv4 LAN del **Mac** en esa red. El USB serie del StickS3 sirve para copiar y ejecutar el adaptador con `firmware/m5_stick_s3/dev/deploy.sh`. El registro HTTP viaja por Wi-Fi. El despliegue copia los archivos propios de PhysicalOS y ejecuta el adaptador en la sesión USB, conservando el firmware y el lanzador de UIFlow2. El registro confirma que el adaptador inicializó la pantalla y llegó al servidor. La prueba de botones del PR #2 comprueba la interacción física por separado.

### Etapas en la consola

Cada etapa del log (`connected`, `identified`, `deploying`, `deployed`, `registered`, `capabilities`, `unknown`, `error`, `disconnected`) también se envía a `POST /api/discovery/report` del servidor local, en segundo plano y sin bloquear el bucle. La consola la muestra como la banda de plug and play y recuerda el transporte de cada ID. Si el servidor no responde, discovery sigue igual.

## Manifiestos e informes

Cada JSON de `manifests/` declara `schema_version`, el `adapter_kind` del §10, la coincidencia USB (`match`), el campo usado para resolver la identidad, la ruta del despliegue y las capacidades de la familia. Documenta cada capacidad con su nombre versionado y `self_test`. Para una capacidad nueva puedes guardar `input_schema` y `output_schema` junto a la autoprueba, como en el [manifiesto del sensor de ejemplo](../skills/learn-unknown-device/examples/manifest.json). El adaptador envía estos esquemas en su registro HTTP autenticado y el servidor publica la capacidad por MCP tras validar su lista de permisos y sus esquemas.

Los informes de dispositivos desconocidos se guardan en `discovery/.state/unknown/`. Incluyen VID, PID, fabricante, producto, serial, ubicación, interfaz y resultados de sondeo disponibles. En una red desconocida sólo se escucha el saludo SSH del par anunciado por DHCP. En puertos `usbmodem` desconocidos se escuchan marcadores de REPL/AT sin enviar comandos. Para `usbserial` y los demás adjuntos USB sólo se recogen los descriptores. Un candidato reconocido que está esperando IP o falla el acceso genera un informe al cambiar su estado y vuelve a intentar el sondeo.

Discovery es el servicio determinista. Detecta, identifica por manifiesto y emparejamiento local, y despliega adaptadores conocidos que se registran con Physical OS. Para hardware desconocido publica el informe JSON de diagnóstico. La skill de OpenClaw consume ese informe para investigar el dispositivo y preparar su soporte. El servicio realiza el despliegue cuando dispone de un manifiesto admitido y de una identidad provisionada.

### Lanzar una familia nueva

Copia al checkout el adaptador revisado y un manifiesto de versión 1 en `discovery/manifests/`. Usa un `adapter_kind` propio. En `match`, declara `transport` (`serial`, `network` o `usb`), `vid`, `pid` y, cuando estén disponibles, `product` y `manufacturer`. Todos se comparan exactamente con los valores del informe.

Elige `identity: "usb_serial"` o `identity: "usb_location"`. Empareja su valor exacto en `DISCOVERY_DEVICE_<ID>_USB_SERIAL` o `DISCOVERY_DEVICE_<ID>_USB_LOCATION`, añade el ID a `DISCOVERY_DEVICE_IDS` y guarda su token provisionado en `DISCOVERY_DEVICE_<ID>_TOKEN`. Usa el serial cuando el dispositivo tenga uno único. La ubicación vincula el perfil al puerto físico. Si dos manifiestos genéricos coinciden, el daemon deja el dispositivo en diagnóstico. Los manifiestos de PineaCam y StickS3 conservan sus sondeos y lanzadores.

Declara `deployment` como ruta a un archivo dentro del checkout. El lanzador usa `uv run python <deployment>` por defecto. Para elegir un comando o argumentos específicos, usa un array como `"entrypoint": ["{python}", "{deployment}", "--port", "{interface}"]`. El proceso recibe el argv directamente. Las plantillas disponibles son `{python}`, `{deployment}`, `{device_id}`, `{interface}`, `{connection}`, `{server_url}`, `{server_port}` y `{label}`. La clave `{connection}` identifica la conexión que está supervisando discovery. Un objeto opcional `environment` admite las mismas plantillas y `{token}`. El token se pasa únicamente por entorno.

El proceso recibe `PHYSICAL_OS_DEVICE_URL`, `PHYSICAL_OS_DEVICE_TOKEN`, `PHYSICAL_OS_DEVICE_ID`, `PHYSICAL_OS_DEVICE_LABEL` y `PHYSICAL_OS_DEVICE_PORT` (el nombre de interfaz del informe). La URL por defecto usa loopback y el puerto del servicio, con opciones `DISCOVERY_SERVER_URL` y `DISCOVERY_DEVICE_<ID>_URL`. Autoriza los nombres en `capabilities` de la credencial local del servidor. El adaptador sigue §10 para registrar sus contratos, publicar `ready` tras pasar sus autopruebas y atender `poll`, `ack` y `result`. Comprueba en `physical_list` que el proveedor publica la capacidad y prueba una invocación con `physical_execute`. Emite `Registered <id> epoch <n>` al confirmar el registro para que aparezca en el log de discovery. El daemon supervisa el proceso, reintenta si termina y lo detiene al retirar el USB. Reinicia discovery después de instalar el manifiesto o cambiar el emparejamiento.

La configuración persistente vive en `discovery/.env`, ignorado por Git. Los perfiles que exigen los scripts upstream se generan en directorios temporales privados y el demonio los retira al arrancar el adaptador o al terminar el proceso. Las credenciales quedan fuera de los informes y del log.

Para ensayar el cambio de dispositivo sin USB, usa [Desarrollo sin hardware](../README.md#desarrollo-sin-hardware).

### Dispositivos aprendidos y bus virtual

Además de `manifests/`, discovery carga lo que deja la skill `learn-unknown-device` en `.state/learned/`: un directorio por dispositivo con `manifest.json`, `adapter.py` y `protocol.json`, y `pairings.env` (0600) con el emparejamiento y el token. Cuando cambia alguno de esos archivos, recarga sin reiniciar y vuelve a identificar los dispositivos que seguían desconocidos. Los IDs aprendidos se suman a `DISCOVERY_DEVICE_IDS`.

Los dispositivos simulados se enchufan en `.state/virtual/`: cada JSON describe los descriptores USB y el pseudoterminal que hace de puerto serie. Discovery los trata como cualquier adjunto serie y marca sus informes con `simulated: true`. `--virtual-only` ignora el árbol USB real y `--env` usa otro archivo de identidades. Así lo arranca `physical-os demo --unknown-device` ([guion](../DEMO.md#momento-estrella-hardware-desconocido)).

## Prueba física

Provisiona una cámara y arranca el servidor y el demonio. Conecta la PineaCam con un cable de datos. Espera las líneas `identificado como PineaCam`, `adaptador desplegado y en ejecución`, `registrado` y `autoprueba JPEG superada`. Comprueba en el servidor que el heartbeat de la cámara publique `vision.capture.v1` con estado `ready`. Retira el cable y verifica el evento `desconectado` en el log y, tras el timeout de heartbeat, el estado offline en el servidor. Vuelve a enchufar el cable y verifica que el mismo ID abra una época de registro nueva.

Si retiras el último dispositivo USB, macOS puede devolver un inventario vacío. Discovery lo interpreta como una desconexión y sigue buscando nuevas conexiones.

En el ensayo con PineaCam, un reenchufe en caliente dejó el dispositivo USB sin enumerar en IOKit y la interfaz `enX` no reapareció. Si ocurre, mantén el cable de datos conectado y apaga y enciende la cámara. Cuando macOS vuelva a mostrar `maixcam2` y asigne una IPv4 al enlace USB, discovery identifica la misma cámara por MAC y la registra en una nueva época. El ensayo conservó la vista ya validada durante la desconexión y pasó de la época 1 a la 2 después de reiniciar la cámara.

Para Wi-Fi, arranca discovery con el perfil configurado y enciende la PineaCam con alimentación independiente. Comprueba en `physical_list` que el mismo ID publica `vision.capture.v1` con estado `ready`. Apágala, espera el timeout de heartbeat y comprueba que al volver a encenderla obtiene una época nueva.

Para el StickS3, con la red y la identidad ya configuradas, conecta su cable USB, espera `registrado` y verifica las capacidades de pantalla en el servidor. Envía una instrucción seguida de una decisión simple y comprueba que el servidor reciba la respuesta del botón. Retira el cable para comprobar la detección de baja USB. Si otra persona está usando el puerto serie, espera a que libere el bloqueo.
