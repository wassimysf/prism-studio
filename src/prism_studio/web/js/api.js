const BASE = "/api/v1";

export class ApiError extends Error {
  constructor(message, status, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers["Content-Type"] = "application/json";
  }
  let reply;
  try {
    reply = await fetch(BASE + path, options);
  } catch {
    throw new ApiError("The server cannot be reached. Check that PRISM Studio is running.", 0, "offline");
  }
  if (reply.status === 204) return null;
  const data = await reply.json().catch(() => null);
  if (!reply.ok) {
    if (reply.status === 401 && path !== "/session") window.dispatchEvent(new Event("signed-out"));
    throw new ApiError(data?.error || `The server answered with HTTP ${reply.status}.`, reply.status, data?.code);
  }
  return data;
}

export const get = (path) => api("GET", path);
export const post = (path, body = {}) => api("POST", path, body);
export const put = (path, body) => api("PUT", path, body);
export const patch = (path, body) => api("PATCH", path, body);
export const remove = (path) => api("DELETE", path);
export const link = (path) => BASE + path;
