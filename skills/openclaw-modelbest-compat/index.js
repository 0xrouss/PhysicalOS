// ModelBest answers 400 content_policy_violation to the whole request when the system
// prompt contains these OpenClaw lines (credential-safety guidance). Drop only those lines.
const REJECTED = [/disabling safeguards/i, /bypass restrictions/i];

function clean(text) {
  if (typeof text !== "string" || !REJECTED.some((pattern) => pattern.test(text))) return text;
  return text.split("\n").filter((line) => !REJECTED.some((pattern) => pattern.test(line))).join("\n");
}

export function filterPayload(payload) {
  if (!Array.isArray(payload?.messages)) return undefined;
  let changed = false;
  const messages = payload.messages.map((message) => {
    if (message?.role !== "system" && message?.role !== "developer") return message;
    if (typeof message.content === "string") {
      const content = clean(message.content);
      if (content === message.content) return message;
      changed = true;
      return { ...message, content };
    }
    if (!Array.isArray(message.content)) return message;
    const content = message.content.map((part) => {
      const text = clean(part?.text);
      if (text === part?.text) return part;
      changed = true;
      return { ...part, text };
    });
    return { ...message, content };
  });
  return changed ? { ...payload, messages } : undefined;
}

export default {
  id: "physicalos-modelbest-compat",
  register(api) {
    api.on("before_model_request", (event) => {
      if (event.runtime !== "embedded" || event.provider !== "modelbest") return;
      const payload = filterPayload(event.payload);
      return payload ? { payload } : undefined;
    });
  },
};
