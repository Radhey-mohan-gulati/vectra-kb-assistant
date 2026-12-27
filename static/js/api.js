/** Everything that talks to the server. */

const TIMEOUT_MS = 90_000; // a sleeping free server needs up to a minute to wake up

/** A random id for this browser. It decides whose tickets you see and holds no personal data. */
function visitorId() {
  const fresh = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
  try {
    const saved = localStorage.getItem("vectra-visitor");
    if (saved) return saved;
    const id = fresh();
    localStorage.setItem("vectra-visitor", id);
    return id;
  } catch {
    return fresh();
  }
}

const visitor = visitorId();
let apiKey = "";

async function request(path, body) {
  const send = () => fetch(path, {
    method: body ? "POST" : "GET",
    headers: {
      "X-Visitor-ID": visitor,
      ...(body && { "Content-Type": "application/json" }),
      ...(apiKey && { "X-API-Key": apiKey }),
    },
    body: body && JSON.stringify(body),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });

  let res;
  try {
    res = await send();
    if (res.status === 401) {
      apiKey = window.prompt("This server needs an access key:") || "";
      res = await send();
    }
  } catch {
    throw new Error("Can't reach the help desk. Check your connection and try again.");
  }
  const data = await res.json().catch(() => ({}));
  if (res.ok) return data;
  if (Array.isArray(data.detail)) {
    throw new Error(data.detail.map((d) => `${d.loc?.at(-1) ?? "Input"}: ${d.msg}`).join(". "));
  }
  throw new Error(data.detail || "The help desk had a problem. Please try again.");
}

export const chat = (message, history, wantTicket) => request("/chat", { message, history, want_ticket: wantTicket });
export const createTicket = (ticket) => request("/tickets", ticket);
export const listTickets = async () => (await request("/tickets")).tickets;
export const listGaps = async () => (await request("/gaps")).gaps;
export const health = () => request("/health");
