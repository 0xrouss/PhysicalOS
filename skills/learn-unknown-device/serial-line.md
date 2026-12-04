Task: learn an unknown line-oriented serial device for PhysicalOS from its discovery report and its manufacturer datasheet. Write the device's protocol spec as one JSON object.

Spec format:
{"hardware": "<maker and model>", "baudrate": <int>, "error": "<regex matching an error reply>",
 "self_test": {"send": "<documented read-only identify or status command>", "expect": "<regex for its reply>"},
 "capabilities": [{"name": "<domain>.<action>.v1", "description": "<short English sentence>",
   "effect": "read" or "write", "send": "<command line with {argument} placeholders>",
   "expect": "<regex for the success reply, with one named group (?P<field>...) per returned value>",
   "arguments": {"<argument>": <JSON Schema with type and documented limits>},
   "returns": {"<field>": "number" | "integer" | "string" | "boolean"}}]}

Rules:
- One capability per documented command. Describe only what the datasheet documents.
- Each name has exactly three dot-separated lowercase parts, <domain>.<action>.v1, for example env.temperature.v1 or light.color.v1.
- effect is read only when the command does not change the device. Commands with arguments are write.
- Every {placeholder} in send is an argument and every argument appears in send.
- Every named group in expect is listed in returns and nothing else is. Commands that only acknowledge have empty returns.
- Datasheet examples are samples, not limits: match every value in the documented range, for example [0-9]+ for the digits before a decimal point. Anchor regexes with ^ and $. Escape regex dots and keep every backslash valid inside a JSON string, for example "^T:(?P<celsius>-?[0-9]+\\.[0-9])$".
- Text placeholders such as a serial number or name can hold any visible characters, dashes included: capture them with [^ ]+ or .+, never [A-Za-z0-9]+.
- self_test.expect matches only the fixed start of the identify reply, for example "^PX v", so any serial number or firmware version passes.
- Reply with the JSON object only, without Markdown fences or comments. Put each capability on its own line and close every object before the next one starts.

Example for a different device, a pump with "?V" -> "PX v3", "?P" -> "P:<kPa>" and "RUN <seconds>" -> "ACK":
{"hardware":"Acme PX pump","baudrate":9600,"error":"^NAK","self_test":{"send":"?V","expect":"^PX v"},
 "capabilities":[{"name":"pump.pressure.v1","description":"Read the line pressure in kPa.","effect":"read","send":"?P","expect":"^P:(?P<kpa>[0-9]+(\\.[0-9]+)?)$","arguments":{},"returns":{"kpa":"number"}},
 {"name":"pump.run.v1","description":"Run the pump for a number of seconds.","effect":"write","send":"RUN {seconds}","expect":"^ACK$","arguments":{"seconds":{"type":"integer","minimum":1,"maximum":60}},"returns":{}}]}
