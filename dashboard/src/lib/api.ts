import { WangerAuth } from "@sdk/browser.ts";
import { type Call, request } from "@sdk/http.ts";
import type { components } from "@sdk/schema.ts";
import { useCallback, useEffect, useRef, useState } from "react";

export type Schemas = components["schemas"];
export interface Page<T> {
  items: T[];
  next_cursor?: string | null;
}

export const PLATFORM = import.meta.env.VITE_PLATFORM_URL.replace(/\/$/, "");
export const auth = new WangerAuth({
  issuer: PLATFORM,
  clientId: "wanger-dashboard",
  redirectUri: `${location.origin}/callback`,
  scope:
    "openid profile email offline_access account billing:read billing:manage notifications:read support developer admin",
});

export function api<T>(method: string, path: string, call?: Call): Promise<T> {
  // Render's free servers sleep; the first request may take most of a minute.
  return request<T>({ baseUrl: PLATFORM, token: () => auth.token(), timeoutMs: 70_000 }, method, path, call);
}

export interface Loaded<T> {
  data: T | undefined;
  error: unknown;
  reload: () => Promise<void>;
}

/** Loads a GET path; keeps the previous data while it reloads. Pass null to wait. */
export function useApi<T>(path: string | null, query?: Call["query"]): Loaded<T> {
  const [state, setState] = useState<{ data?: T; error?: unknown }>({});
  const latest = useRef(0);
  const key = JSON.stringify(query ?? {});
  const reload = useCallback(async () => {
    const mine = ++latest.current;
    if (path === null) return;
    try {
      const data = await api<T>("GET", path, { query: JSON.parse(key) });
      if (mine === latest.current) setState({ data });
    } catch (error) {
      if (mine === latest.current) setState((old) => ({ ...old, error }));
    }
  }, [path, key]);
  useEffect(() => {
    setState((old) => ({ data: old.data }));
    void reload();
  }, [reload]);
  return { data: state.data, error: state.error, reload };
}

/** A cursor-paged list. */
export function usePages<T>(path: string, query?: Call["query"]) {
  const first = useApi<Page<T>>(path, { limit: 25, ...query });
  const [more, setMore] = useState<Page<T>[]>([]);
  const [error, setError] = useState<unknown>();
  useEffect(() => {
    setMore([]);
    setError(undefined);
  }, [first.data]);
  const cursor = (more.at(-1) ?? first.data)?.next_cursor;
  const loadMore = cursor
    ? async () => {
        try {
          const page = await api<Page<T>>("GET", path, { query: { limit: 25, ...query, cursor } });
          setMore((old) => [...old, page]);
        } catch (failure) {
          setError(failure);
        }
      }
    : undefined;
  const data = first.data && [first.data, ...more].flatMap((page) => page.items);
  return { data, error: first.error ?? error, reload: first.reload, loadMore };
}
