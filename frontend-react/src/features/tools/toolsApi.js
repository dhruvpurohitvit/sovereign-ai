import { request } from "../../api";

const send = (method, path, body = {}) =>
  request(`/tools${path}`, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const server = (name) => `/servers/${encodeURIComponent(name)}`;
const tool = (item) => `${server(item.server)}/tools/${encodeURIComponent(item.tool)}`;

// Owner only; the server checks it (backend/routes_tools.py).
export const toolsApi = {
  overview: () => request("/tools"),
  status: () => request("/tools/status"),
  stop: () => send("POST", "/stop"),
  resume: () => send("POST", "/resume"),
  desktop: () => request("/tools/desktop"),
  allowProgram: (program) => send("POST", "/desktop/allow", { program }),
  forbidProgram: (program) => send("POST", "/desktop/forbid", { program }),
  decide: (id, allow) => send("POST", "/desktop/decide", { id, allow }),
  grant: (values) => send("POST", "/grants", values),
  revokeGrant: (values) => send("POST", "/grants/revoke", values),
  addServer: (values) => send("POST", "/servers", values),
  reviewServer: (name) => request(`/tools${server(name)}/review`),
  approveServer: (name, seen) => send("POST", `${server(name)}/approve`, { seen }),
  inspectServer: (name) => send("POST", `${server(name)}/inspect`),
  revokeServer: (name) => send("POST", `${server(name)}/revoke`),
  removeServer: (name) => send("DELETE", server(name)),
  approveTool: (item, capabilities) => send("POST", `${tool(item)}/approve`, { seen: item.seen, capabilities }),
  revokeTool: (item) => send("POST", `${tool(item)}/revoke`),
};
