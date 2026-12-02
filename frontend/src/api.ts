let csrf = "";
export function setCsrf(value: string) {
  csrf = value;
}
export async function api<T = any>(
  path: string,
  options: RequestInit = {},
  onHeaders?: (headers: Headers) => void,
): Promise<T> {
  const form = options.body instanceof FormData;
  const request = () =>
    fetch("/api" + path, {
      credentials: "same-origin",
      ...options,
      headers: {
        ...(!form ? { "Content-Type": "application/json" } : {}),
        "X-CSRF-Token": csrf,
        ...options.headers,
      },
    });
  let response = await request();
  if (response.status === 401 && path !== "/bootstrap") {
    const refreshed = await fetch("/api/bootstrap", {
      credentials: "same-origin",
    });
    if (refreshed.ok) {
      csrf = (await refreshed.json()).csrf;
      response = await request();
    }
  }
  let value: any;
  try {
    value = await response.json();
  } catch {
    throw Error("服务返回了无法识别的响应，请检查平台连接");
  }
  if (!response.ok)
    throw Error(
      typeof value.detail === "string"
        ? value.detail
        : JSON.stringify(value.detail || value),
    );
  onHeaders?.(response.headers);
  return value;
}
export const post = <T = any>(path: string, body: any = {}) =>
  api<T>(path, { method: "POST", body: JSON.stringify(body) });
export const put = <T = any>(path: string, body: any) =>
  api<T>(path, { method: "PUT", body: JSON.stringify(body) });
