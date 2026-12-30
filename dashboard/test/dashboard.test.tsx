import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { fillDays, readFeatures, writeFeatures } from "../src/admin/platform.tsx";
import { App, match } from "../src/app.tsx";
import { auth, usePages } from "../src/lib/api.ts";
import { DayLine, niceMax } from "../src/lib/chart.tsx";
import { LanguageProvider } from "../src/lib/i18n.tsx";
import { Action, Form, Table } from "../src/lib/ui.tsx";
import { Overview } from "../src/user/pages.tsx";

const show = (node: ReactNode) => render(<LanguageProvider>{node}</LanguageProvider>);
let answers: Record<string, unknown>;
let calls: { url: URL; method: string; body: any }[];

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("lang", "en");
  history.replaceState(null, "", "/");
  answers = {};
  calls = [];
  vi.spyOn(auth, "token").mockResolvedValue("t");
  vi.stubGlobal("fetch", async (input: string, init: RequestInit) => {
    const url = new URL(input);
    calls.push({ url, method: init.method!, body: init.body && JSON.parse(init.body as string) });
    const answer = answers[`${init.method} ${url.pathname}`] as any;
    if (answer === undefined) return Response.json({ error: { code: "not_found", message: "Not found", request_id: "r" } }, { status: 404 });
    if (answer?.error) return Response.json({ error: { message: "", request_id: "0123456789abcdef", ...answer.error } }, { status: 409 });
    return Response.json(typeof answer === "function" ? answer(url) : answer);
  });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("routes", () => {
  expect(match("/tickets/abc")?.id).toBe("abc");
  expect(match("/admin/users/")?.route.path).toBe("/admin/users");
  expect(match("/tickets/a/b")).toBeUndefined();
});

test("a visitor sees the sign-in page, in both languages", async () => {
  show(<App />);
  expect(await screen.findByRole("button", { name: "Sign in with Wanger ID" })).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "فارسی" }));
  expect(document.documentElement.dir).toBe("rtl");
  expect(screen.getByRole("button", { name: "ورود با حساب وانگر" })).toBeTruthy();
});

test("a forged callback does not sign anybody in and does not loop", async () => {
  history.replaceState(null, "", "/callback?code=x&state=forged");
  show(<App />);
  expect((await screen.findByRole("alert")).textContent).toContain("did not complete");
  expect(location.search).toBe("");
  expect(calls).toHaveLength(0);
});

test("the overview shows the plan and redeems a code", async () => {
  answers = {
    "GET /v1/me/billing": { plan: "studio", plan_name_en: "Studio", plan_name_fa: "استودیو", credits: 12500, subscription: null },
    "GET /v1/me/entitlements": [{ feature: "exports", used: 2, limit: null, resets_at: null }],
    "GET /v1/me/credits/transactions": { items: [] },
    "POST /v1/me/promotions/redeem": { error: { code: "promotion_not_valid" } },
  };
  show(<Overview />);
  expect(await screen.findByText("12,500")).toBeTruthy();
  expect(await screen.findByText("Unlimited")).toBeTruthy();
  await userEvent.type(screen.getByLabelText("Code"), "GIFT");
  await userEvent.click(screen.getByRole("button", { name: "Redeem" }));
  expect((await screen.findByRole("alert")).textContent).toContain("This code is not valid. [89abcdef]");
  expect(calls.at(-1)!.body).toEqual({ code: "GIFT" });
});

test("forms send typed values and keep the text when sending fails", async () => {
  const submit = vi.fn().mockRejectedValueOnce(new Error("x")).mockResolvedValue(undefined);
  show(
    <Form
      button="Send"
      submit={submit}
      fields={[
        { name: "count", label: "Count", type: "number" },
        { name: "urls", label: "Urls", type: "lines" },
        { name: "on", label: "On", type: "checkbox" },
        { name: "note", label: "Note" },
      ]}
    />,
  );
  await userEvent.type(screen.getByLabelText("Count"), "5");
  await userEvent.type(screen.getByLabelText("Urls"), "https://a{enter}https://b");
  await userEvent.click(screen.getByLabelText("On"));
  await userEvent.click(screen.getByRole("button"));
  await screen.findByRole("alert");
  expect((screen.getByLabelText("Count") as HTMLInputElement).value).toBe("5");
  await userEvent.click(screen.getByRole("button"));
  await screen.findByText("Done");
  expect(submit).toHaveBeenLastCalledWith({ count: 5, urls: ["https://a", "https://b"], on: true, note: null });
});

test("a dangerous action asks first and cannot run twice at once", async () => {
  let finish = () => {};
  const run = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
  show(<Action run={run} confirm="Sure?">Go</Action>);
  await userEvent.click(screen.getByRole("button"));
  expect(run).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button"));
  await userEvent.click(screen.getByRole("button"));
  expect(run).toHaveBeenCalledTimes(1);
  expect(confirm).toHaveBeenCalledTimes(2);
  finish();
  await waitFor(() => expect((screen.getByRole("button") as HTMLButtonElement).disabled).toBe(false));
});

test("lists load page by page", async () => {
  answers["GET /v1/things"] = (url: URL) => (url.searchParams.get("cursor") ? { items: [{ id: "b" }] } : { items: [{ id: "a" }], next_cursor: "c1" });
  function List() {
    const { data, loadMore } = usePages<{ id: string }>("/v1/things");
    return <Table rows={data ?? []} id={(row) => row.id} more={loadMore} columns={[{ head: "Id", cell: (row) => row.id }]} />;
  }
  show(<List />);
  await userEvent.click(await screen.findByRole("button", { name: "More" }));
  await screen.findByText("b");
  expect(screen.getByText("a")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

test("plan features read and write the same text", () => {
  const text = "academy exports 20 month\n* ai - none\nduo online x none";
  expect(writeFeatures(readFeatures(text))).toBe(text);
  expect(readFeatures(text)[2]).toMatchObject({ enabled: false, limit_value: null });
  for (const bad of ["academy", "a b -5 day", "a b 5 week", "a b 1.5 day"]) expect(() => readFeatures(bad)).toThrow();
});

test("chart days without events are zero", () => {
  const days = fillDays([{ day: "2026-12-24", value: 3 }], 3, new Date("2026-12-25T10:00:00Z"));
  expect(days).toEqual([{ day: "2026-12-23", value: 0 }, { day: "2026-12-24", value: 3 }, { day: "2026-12-25", value: 0 }]);
  expect([0, 7, 12, 480].map(niceMax)).toEqual([4, 10, 20, 500]);
});

test("the chart answers to the keyboard and has a table", async () => {
  show(<DayLine title="Events" points={[{ day: "2026-12-24", value: 3 }, { day: "2026-12-25", value: 8 }]} />);
  fireEvent.keyDown(screen.getByRole("img"), { key: "ArrowLeft" });
  expect(document.querySelector(".readout")!.textContent).toContain("8");
  expect(document.querySelectorAll(".chart tbody tr")).toHaveLength(2);
});
