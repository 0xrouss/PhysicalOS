#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ "$#" -ne 1 ] || [ ! -f config.json ]; then
    printf '%s\n' 'Configure config.json and pass the USB serial port.' >&2
    exit 1
fi
port=$1
mpremote_command=${MPREMOTE:-mpremote}
"$mpremote_command" connect "$port" resume +    + cp src/stick_protocol.py :/flash/stick_protocol.py +    + cp src/stick_ui.py :/flash/stick_ui.py +    + cp config.json :/flash/physicalos_stick.json +    + run src/run_stick.py
