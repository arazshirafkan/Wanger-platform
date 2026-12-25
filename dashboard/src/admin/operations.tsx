import { useState } from "react";

import { api, type Schemas, useApi, usePages } from "../lib/api.ts";
import { useLanguage } from "../lib/i18n.tsx";
import { Action, Card, Fold, Form, Show, State, Table, Tile } from "../lib/ui.tsx";

type Product = Schemas["ProductOut"];

export function Operations() {
  const { t, lang, num, date } = useLanguage();
  const alerts = usePages<Schemas["AlertOut"]>("/v1/admin/alerts");
  const overview = useApi<Schemas["JobOverview"]>("/v1/admin/jobs/overview");
  const failed = usePages<Schemas["JobOut"]>("/v1/admin/jobs", { status: "dead" });
  const count = (status: string) => (overview.data?.counts ?? []).filter((row) => row.status === status).reduce((sum, row) => sum + row.count, 0);
  const change = async (method: string, path: string) => {
    await api(method, path);
    await Promise.all([alerts.reload(), overview.reload(), failed.reload()]);
  };
  return (
    <>
      <h1>{t("هشدارها و کارها", "Alerts and jobs")}</h1>
      <Card title={t("هشدارها", "Alerts")}>
        <Show of={alerts}>
          {(rows) => (
            <Table
              rows={rows}
              more={alerts.loadMore}
              id={(row) => row.id}
              empty={t("هیچ هشداری نبوده است.", "There have been no alerts.")}
              columns={[
                { head: t("هشدار", "Alert"), cell: (row) => (lang === "fa" ? row.title_fa : row.title_en) },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.resolved_at ? "resolved" : row.severity === "critical" ? "critical" : "open"} /> },
                { head: t("شروع", "Started"), cell: (row) => date(row.created_at, true) },
                { head: t("تکرار", "Times"), cell: (row) => num(row.count), end: true },
                { head: t("خبر رسید", "Somebody was told"), cell: (row) => (row.told ? t("بله", "Yes") : t("نه", "No")) },
                {
                  head: "",
                  cell: (row) =>
                    !row.resolved_at && (
                      <Action confirm={t("این هشدار بسته شود؟ اگر مشکل تکرار شود، هشدار تازه می‌آید.", "Close this alert? If the problem happens again, a new alert comes.")} run={() => change("POST", `/v1/admin/alerts/${row.id}/resolve`)}>
                        {t("بستن", "Close")}
                      </Action>
                    ),
                },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("کارهای پس‌زمینه", "Background jobs")}>
        <Show of={overview}>
          {(data) => (
            <div className="tiles">
              <Tile label={t("شکست‌خورده", "Failed")} value={num(count("dead"))} />
              <Tile label={t("در صف", "Waiting")} value={num(count("pending"))} />
              <Tile label={t("قدیمی‌ترین کار عقب‌مانده (ثانیه)", "Oldest overdue job (seconds)")} value={num(data.waiting_seconds)} />
            </div>
          )}
        </Show>
        <Show of={failed}>
          {(rows) => (
            <Table
              rows={rows}
              more={failed.loadMore}
              id={(row) => row.id}
              empty={t("هیچ کار شکست‌خورده‌ای نیست.", "No job has failed.")}
              columns={[
                { head: t("کار", "Job"), cell: (row) => <code dir="ltr">{row.kind}</code> },
                { head: t("خطا", "Error"), cell: (row) => <code dir="ltr">{row.last_error}</code> },
                { head: t("زمان", "Time"), cell: (row) => date(row.finished_at ?? row.created_at, true) },
                {
                  head: "",
                  cell: (row) => (
                    <>
                      <Action run={() => change("POST", `/v1/admin/jobs/${row.id}/retry`)}>{t("اجرای دوباره", "Run again")}</Action>{" "}
                      <Action kind="danger" confirm={t("این کار برای همیشه کنار گذاشته شود؟", "Give up on this job for good?")} run={() => change("DELETE", `/v1/admin/jobs/${row.id}`)}>
                        {t("کنار گذاشتن", "Discard")}
                      </Action>
                    </>
                  ),
                },
              ]}
            />
          )}
        </Show>
      </Card>
    </>
  );
}

export function ProductConfig() {
  const { t, name, num } = useLanguage();
  const products = useApi<Product[]>("/v1/admin/products");
  const [chosen, setChosen] = useState("*");
  const base = `/v1/admin/config/${encodeURIComponent(chosen)}`;
  const flags = useApi<Schemas["FlagOut"][]>(`${base}/flags`);
  const settings = useApi<Schemas["SettingOut"][]>(`${base}/settings`);
  const key = { name: "key", label: t("شناسه (حروف کوچک انگلیسی)", "Key (lower case)"), required: true };
  const description = { name: "description", label: t("توضیح", "Description") };
  const open = { name: "public", label: t("برنامه‌ی روی گوشی یا مرورگر کاربر هم ببیند", "Apps on the user's device may see it"), type: "checkbox" as const };
  const saveFlag = async (id: string, body: Record<string, unknown>) => {
    await api("PUT", `${base}/flags/${encodeURIComponent(id)}`, { body });
    await flags.reload();
  };
  const userField = { name: "user_id", label: t("شناسه‌ی کاربر", "User id"), required: true };
  return (
    <>
      <h1>{t("پرچم‌ها و تنظیمات", "Flags and settings")}</h1>
      <Card>
        <label htmlFor="config-product">{t("محصول", "Product")}</label>
        <select id="config-product" value={chosen} onChange={(event) => setChosen(event.target.value)}>
          <option value="*">{t("همه‌ی محصول‌ها", "Every product")}</option>
          {(products.data ?? []).map((product) => (
            <option key={product.slug} value={product.slug}>
              {name(product)}
            </option>
          ))}
        </select>
      </Card>
      <Card title={t("پرچم‌ها", "Feature flags")}>
        <Show of={flags}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.key}
              columns={[
                { head: t("شناسه", "Key"), cell: (row) => <code dir="ltr">{row.key}</code> },
                { head: t("توضیح", "Description"), cell: (row) => row.description },
                { head: t("سهم کاربران", "Share of users"), cell: (row) => `${num(row.percentage ?? 100)}${t("٪", "%")}`, end: true },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.enabled ? "active" : "disabled"} /> },
                {
                  head: "",
                  cell: ({ key: id, product_slug: _, ...row }) => (
                    <>
                      <Action kind={row.enabled ? "danger" : "secondary"} confirm={row.enabled ? t(`«${id}» برای همه خاموش شود؟`, `Switch "${id}" off for everybody?`) : undefined} run={() => saveFlag(id, { ...row, enabled: !row.enabled })}>
                        {row.enabled ? t("خاموش کردن", "Switch off") : t("روشن کردن", "Switch on")}
                      </Action>
                      <Fold title={t("یک کاربر خاص", "One user")}>
                        <Form
                          fields={[userField, { name: "enabled", label: t("روشن", "On"), type: "checkbox", value: true }]}
                          button={t("ثبت", "Record")}
                          submit={({ user_id, enabled }) => api("PUT", `${base}/flags/${id}/users/${encodeURIComponent(user_id)}`, { body: { enabled } })}
                        />
                      </Fold>
                      <Action
                        kind="danger"
                        confirm={t(`«${id}» حذف شود؟`, `Delete "${id}"?`)}
                        run={async () => {
                          await api("DELETE", `${base}/flags/${id}`);
                          await flags.reload();
                        }}
                      >
                        {t("حذف", "Delete")}
                      </Action>
                    </>
                  ),
                },
              ]}
            />
          )}
        </Show>
        <Fold title={t("ساخت یا تغییر پرچم", "Add or change a flag")}>
          <Form
            fields={[
              key,
              description,
              { name: "enabled", label: t("روشن", "On"), type: "checkbox", value: true },
              { name: "percentage", label: t("برای چند درصد کاربران", "Percent of users"), type: "number", min: 0, max: 100, value: 100, required: true },
              open,
            ]}
            button={t("ذخیره‌ی پرچم", "Save flag")}
            submit={({ key: id, description: text, ...body }) => saveFlag(id, { ...body, description: text ?? "" })}
          />
        </Fold>
      </Card>
      <Card title={t("تنظیمات", "Settings")}>
        <Show of={settings}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.key}
              columns={[
                { head: t("شناسه", "Key"), cell: (row) => <code dir="ltr">{row.key}</code> },
                { head: t("توضیح", "Description"), cell: (row) => row.description },
                { head: t("مقدار", "Value"), cell: (row) => <code dir="ltr">{JSON.stringify(row.value)}</code> },
                {
                  head: "",
                  cell: (row) => (
                    <Action
                      kind="danger"
                      confirm={t(`«${row.key}» حذف شود؟`, `Delete "${row.key}"?`)}
                      run={async () => {
                        await api("DELETE", `${base}/settings/${row.key}`);
                        await settings.reload();
                      }}
                    >
                      {t("حذف", "Delete")}
                    </Action>
                  ),
                },
              ]}
            />
          )}
        </Show>
        <Fold title={t("ساخت یا تغییر تنظیم", "Add or change a setting")}>
          <Form
            fields={[
              key,
              description,
              { name: "value", label: t("مقدار", "Value"), type: "textarea", required: true, hint: t("JSON، یا متن ساده. رمز و کلید اینجا نگذارید.", "JSON, or plain text. Never a password or key.") },
              open,
            ]}
            button={t("ذخیره‌ی تنظیم", "Save setting")}
            submit={async ({ key: id, description: text, value, ...body }) => {
              await api("PUT", `${base}/settings/${encodeURIComponent(id)}`, { body: { ...body, description: text ?? "", value: parsed(value) } });
              await settings.reload();
            }}
          />
        </Fold>
      </Card>
    </>
  );
}

/** Numbers, lists and so on when it is JSON; everything else is meant as text. */
export function parsed(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}
