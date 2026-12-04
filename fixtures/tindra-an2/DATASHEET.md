# Tindra Labs AN-2 Ambient Node: serial protocol (firmware 2.1)

USB CDC serial, USB ID 1209:0010. Port settings 115200 baud, 8N1. Commands and replies are ASCII lines ending in `\n`.
Each command gets exactly one reply line within 200 ms.

| Command | Reply | Meaning |
| --- | --- | --- |
| `?ID` | `AN-2 TINDRA fw2.1 sn<serial>` | Identify the node. Read-only and safe to send at any time. |
| `?T` | `T:<celsius>`, e.g. `T:23.4` | Air temperature in °C with one decimal, -20.0 to 60.0. |
| `?L` | `L:<lux>`, e.g. `L:312` | Ambient light in lux as an integer, 0 to 20000. |
| `LED <r> <g> <b>` | `OK` | Set the RGB light ring. Each channel is an integer 0-255, e.g. `LED 255 0 0` for red. |
| `LED OFF` | `OK` | Turn the light ring off. |

Errors reply `E:CMD` for an unknown command and `E:ARG` for an invalid argument. The node keeps no other state.
