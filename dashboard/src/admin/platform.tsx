import { useState } from "react";

import { api, type Schemas, useApi, usePages } from "../lib/api.ts";
import { DayLine } from "../lib/chart.tsx";
import { useLanguage } from "../lib/i18n.tsx";
import { Link } from "../lib/router.tsx";
import { Action, Card, Fold, type FieldSpec, Form, Problem, Secret, Show, State, Table, Tile, useStateName } from "../lib/ui.tsx";
import { useProductNames } from "../user/pages.tsx";

type Product = Schemas["ProductOut"];
interface Usage {
  day: string;
  credential: string;
  requests: number;
  errors: number;
  limited: number;
}

export function AdminHome() {
  const { t, num } = useLanguage();
  const product = useProductNames();
  const users = useApi<{ total: number | null; by_product: Record<string, number> }>("/v1/admin/overview/users");
  const billing = useApi<{ subscriptions: Record<string, number>; credits_30_days: { source: string; kind: string; amount: number }[] }>("/v1/admin/billing/overview");
  const costs = useApi<{ product: string; provider: string; quantity: number; cost_micros: number }[]>("/v1/admin/billing/costs");
  const messages = useApi<{ channels: Record<string, Record<string, number>>; problems: { channel: string; product: string; event: string; error: string }[] }>("/v1/admin/notifications/overview");
  return (
    <>
      <h1>{t("نمای کلی", "Overview")}</h1>
      <Show of={users}>
        {(data) => (
          <>
            {data.total !== null && (
              <div className="tiles">
                <Tile label={t("کاربران", "Users")} value={num(data.total)} />
                <Tile label={t("اشتراک‌های فعال", "Active subscriptions")} value={billing.data ? num(Object.values(billing.data.subscriptions).reduce((a, b) => a + b, 0)) : "—"} />
              </div>
            )}
            <Card title={t("کاربران هر محصول", "Users per product")}>
              <Table
                rows={Object.entries(data.by_product).sort((a, b) => b[1] - a[1])}
                id={([slug]) => slug}
                columns={[
                  { head: t("محصول", "Product"), cell: ([slug]) => product(slug) },
                  { head: t("کاربر", "Users"), end: true, cell: ([, count]) => num(count) },
                ]}
              />
            </Card>
          </>
        )}
      </Show>
      <Card title={t("اعتبار در ۳۰ روز گذشته", "Credits in the last 30 days")}>
        <Show of={billing}>
          {(data) => (
            <Table
              rows={data.credits_30_days}
              id={(row) => `${row.source}/${row.kind}`}
              columns={[
                { head: t("منبع", "Source"), cell: (row) => row.source },
                { head: t("نوع", "Kind"), cell: (row) => row.kind },
                { head: t("جمع", "Total"), end: true, cell: (row) => <span dir="ltr">{num(row.amount)}</span> },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("هزینه‌ی سرویس‌های بیرونی در ۳۰ روز", "Cost of outside providers in 30 days")}>
        <Show of={costs}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => `${row.product}/${row.provider}`}
              columns={[
                { head: t("محصول", "Product"), cell: (row) => product(row.product) },
                { head: t("سرویس", "Provider"), cell: (row) => row.provider },
                { head: t("هزینه (دلار)", "Cost (USD)"), end: true, cell: (row) => num(row.cost_micros / 1_000_000) },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("ارسال پیام در ۷ روز گذشته", "Messages in the last 7 days")}>
        <Show of={messages}>
          {(data) => (
            <>
              <Table
                rows={Object.entries(data.channels).flatMap(([channel, counts]) => Object.entries(counts).map(([status, count]) => ({ channel, status, count })))}
                id={(row) => `${row.channel}/${row.status}`}
                columns={[
                  { head: t("کانال", "Channel"), cell: (row) => row.channel },
                  { head: t("نتیجه", "Result"), cell: (row) => row.status },
                  { head: t("تعداد", "Count"), end: true, cell: (row) => num(row.count) },
                ]}
              />
              {data.problems.length > 0 && (
                <Fold title={t("آخرین خطاها", "Latest failures")}>
                  <Table
                    rows={data.problems.map((problem, index) => ({ ...problem, index }))}
                    id={(row) => String(row.index)}
                    columns={[
                      { head: t("محصول", "Product"), cell: (row) => product(row.product) },
                      { head: t("رویداد", "Event"), cell: (row) => row.event },
                      { head: t("خطا", "Error"), cell: (row) => <span dir="ltr">{row.error}</span> },
                    ]}
                  />
                </Fold>
              )}
            </>
          )}
        </Show>
      </Card>
    </>
  );
}

export function Products() {
  const { t, name } = useLanguage();
  const products = useApi<Product[]>("/v1/admin/products");
  return (
    <>
      <h1>{t("محصول‌ها", "Products")}</h1>
      <Card>
        <Show of={products}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.slug}
              columns={[
                { head: t("محصول", "Product"), cell: (row) => <Link to={`/admin/products/${row.slug}`}>{name(row)}</Link> },
                { head: t("شناسه", "Slug"), cell: (row) => <code>{row.slug}</code> },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.status ?? "planned"} /> },
                { head: t("داده‌ی حساس", "Sensitive data"), cell: (row) => (row.sensitive ? t("بله", "Yes") : t("نه", "No")) },
              ]}
            />
          )}
        </Show>
        <Fold title={t("محصول جدید", "New product")}>
          <Form
            fields={[
              { name: "slug", label: t("شناسه (انگلیسی)", "Slug"), required: true },
              { name: "name_fa", label: t("نام فارسی", "Persian name"), required: true },
              { name: "name_en", label: t("نام انگلیسی", "English name"), required: true },
              { name: "url", label: t("آدرس", "Address"), type: "url" },
              { name: "sensitive", label: t("داده‌ی حساس دارد", "Holds sensitive data"), type: "checkbox" },
            ]}
            button={t("ساخت", "Create")}
            submit={async (values) => {
              await api("POST", "/v1/admin/products", { body: values });
              await products.reload();
            }}
          />
        </Fold>
      </Card>
    </>
  );
}

const USER_SCOPES = ["openid", "profile", "email", "offline_access", "account", "billing:read", "billing:manage", "notifications:read", "support"];
const SERVICE_SCOPES = ["users:read", "users:link", "entitlements:read", "usage:write", "credits:consume", "notifications:send", "notifications:manage", "webhooks:manage", "events:publish", "status:write", "analytics:write", "analytics:read"];
const boxes = (scopes: string[], on: string[] = []): FieldSpec[] => scopes.map((scope) => ({ name: scope, label: scope, type: "checkbox", value: on.includes(scope) }));

export function OneProduct({ slug }: { slug: string }) {
  const { t, name, num, date } = useLanguage();
  const state = useStateName();
  const path = `/v1/admin/products/${encodeURIComponent(slug)}`;
  const products = useApi<Product[]>("/v1/admin/products");
  const clients = useApi<Schemas["ClientOut"][]>(`${path}/clients`);
  const keys = useApi<Schemas["KeyOut"][]>(`${path}/keys`);
  const usage = useApi<Usage[]>(`${path}/usage`);
  const [secret, setSecret] = useState<{ label: string; value: string }>();
  const product = products.data?.find((item) => item.slug === slug);
  const reveal = (label: string, value?: string | null) => setSecret(value ? { label, value } : undefined);
  const totals = new Map<string, number>();
  for (const row of usage.data ?? []) totals.set(row.day, (totals.get(row.day) ?? 0) + row.requests);
  return (
    <>
      <h1>{product ? name(product) : slug}</h1>
      <Problem error={products.error} />
      {secret && <Secret {...secret} />}
      {product && (
        <Card title={t("مشخصات", "Details")}>
          <Form
            keep
            fields={[
              { name: "name_fa", label: t("نام فارسی", "Persian name"), value: product.name_fa, required: true },
              { name: "name_en", label: t("نام انگلیسی", "English name"), value: product.name_en, required: true },
              { name: "url", label: t("آدرس", "Address"), type: "url", value: product.url },
              { name: "status", label: t("وضعیت", "Status"), value: product.status, options: ["planned", "active", "retired"].map((value) => [value, state(value)]) },
              { name: "sensitive", label: t("داده‌ی حساس دارد", "Holds sensitive data"), type: "checkbox", value: product.sensitive },
            ]}
            button={t("ذخیره", "Save")}
            submit={async (values) => {
              await api("PATCH", path, { body: values });
              await products.reload();
            }}
          />
        </Card>
      )}
      <Card title={t("کلیدهای API برای سرور یا ربات", "API keys for servers and bots")}>
        <Show of={keys}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.id}
              columns={[
                { head: t("نام", "Name"), cell: (row) => row.name },
                { head: t("کلید", "Key"), cell: (row) => <code dir="ltr">{row.prefix}…</code> },
                { head: t("محیط", "Environment"), cell: (row) => <State of={row.revoked_at ? "revoked" : row.environment} /> },
                { head: t("پایان", "Expires"), cell: (row) => date(row.expires_at) },
                { head: t("آخرین استفاده", "Last used"), cell: (row) => date(row.last_used_at) },
                {
                  head: "",
                  cell: (row) =>
                    !row.revoked_at && (
                      <div className="actions">
                        <Action
                          confirm={t("کلید تازه ساخته شود؟ کلید قبلی ۲۴ ساعت دیگر کار می‌کند.", "Make a new key? The old one works for 24 more hours.")}
                          run={async () => {
                            const made = await api<{ key: string }>("POST", `${path}/keys/${row.id}/rotate`, { body: { overlap_hours: 24 } });
                            reveal(row.name, made.key);
                            await keys.reload();
                          }}
                        >
                          {t("تعویض", "Rotate")}
                        </Action>
                        <Action
                          kind="danger"
                          confirm={t("این کلید فوراً از کار بیفتد؟", "Stop this key now?")}
                          run={async () => {
                            await api("DELETE", `${path}/keys/${row.id}`);
                            await keys.reload();
                          }}
                        >
                          {t("باطل کردن", "Revoke")}
                        </Action>
                      </div>
                    ),
                },
              ]}
            />
          )}
        </Show>
        <Fold title={t("کلید جدید", "New key")}>
          <Form
            fields={[
              { name: "name", label: t("نام", "Name"), required: true },
              { name: "environment", label: t("محیط", "Environment"), options: [["test", state("test")], ["live", state("live")]] },
              { name: "expires_in_days", label: t("چند روز معتبر باشد", "Valid for days"), type: "number", min: 1 },
              ...boxes(SERVICE_SCOPES),
            ]}
            button={t("ساخت کلید", "Create key")}
            submit={async ({ name: label, environment, expires_in_days, ...on }) => {
              const made = await api<{ key: string }>("POST", `${path}/keys`, { body: { name: label, environment, expires_in_days, scopes: SERVICE_SCOPES.filter((scope) => on[scope]) } });
              reveal(label, made.key);
              await keys.reload();
            }}
          />
        </Fold>
      </Card>
      <Card title={t("برنامه‌های ورود (OIDC)", "Sign-in clients (OIDC)")}>
        <Show of={clients}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.id}
              columns={[
                { head: t("نام", "Name"), cell: (row) => row.name },
                { head: "client_id", cell: (row) => <code dir="ltr">{row.id}</code> },
                { head: t("آدرس‌های بازگشت", "Redirect addresses"), cell: (row) => <code dir="ltr">{row.redirect_uris.join(" ")}</code> },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.status} /> },
                {
                  head: "",
                  cell: (row) => (
                    <div className="actions">
                      {row.kind === "confidential" && (
                        <Action
                          confirm={t("رمز تازه ساخته شود؟ رمز قبلی فوراً از کار می‌افتد.", "Make a new secret? The old one stops at once.")}
                          run={async () => reveal(row.name, (await api<{ secret: string }>("POST", `${path}/clients/${row.id}/secret`)).secret)}
                        >
                          {t("رمز تازه", "New secret")}
                        </Action>
                      )}
                      <Action
                        run={async () => {
                          await api("PATCH", `${path}/clients/${row.id}`, { body: { status: row.status === "active" ? "disabled" : "active" } });
                          await clients.reload();
                        }}
                      >
                        {row.status === "active" ? t("غیرفعال کردن", "Disable") : t("فعال کردن", "Enable")}
                      </Action>
                    </div>
                  ),
                },
              ]}
            />
          )}
        </Show>
        <Fold title={t("برنامه‌ی ورود جدید", "New sign-in client")}>
          <Form
            fields={[
              { name: "name", label: t("نام", "Name"), required: true },
              { name: "kind", label: t("نوع", "Kind"), options: [["public", t("مرورگر یا موبایل", "Browser or mobile")], ["confidential", t("سرور", "Server")]] },
              { name: "redirect_uris", label: t("آدرس‌های بازگشت (هر خط یکی)", "Redirect addresses (one per line)"), type: "lines" },
              { name: "post_logout_redirect_uris", label: t("آدرس‌های پس از خروج", "Addresses after sign-out"), type: "lines" },
              ...boxes(USER_SCOPES, ["openid", "profile", "email", "offline_access"]),
            ]}
            button={t("ساخت", "Create")}
            submit={async (values) => {
              const { name: label, kind, redirect_uris, post_logout_redirect_uris } = values;
              const made = await api<Schemas["NewClient"]>("POST", `${path}/clients`, { body: { name: label, kind, redirect_uris, post_logout_redirect_uris, scopes: USER_SCOPES.filter((scope) => values[scope]) } });
              reveal(label, made.client_secret);
              await clients.reload();
            }}
          />
        </Fold>
      </Card>
      <Card title={t("مصرف API", "API usage")}>
        <DayLine title={t("درخواست در روز", "Requests per day")} points={[...totals].map(([day, value]) => ({ day, value })).sort((a, b) => a.day.localeCompare(b.day))} />
        <Show of={usage}>
          {(rows) => (
            <Table
              rows={rows.slice(0, 30)}
              id={(row) => row.day + row.credential}
              columns={[
                { head: t("روز", "Day"), cell: (row) => date(row.day) },
                { head: t("اعتبارنامه", "Credential"), cell: (row) => <code dir="ltr">{row.credential}</code> },
                { head: t("درخواست", "Requests"), end: true, cell: (row) => num(row.requests) },
                { head: t("خطا", "Errors"), end: true, cell: (row) => num(row.errors) },
                { head: t("محدودشده", "Limited"), end: true, cell: (row) => num(row.limited) },
              ]}
            />
          )}
        </Show>
      </Card>
    </>
  );
}

/** One feature per line: `product feature limit period`; `-` for unlimited, `x` for not included. */
export function readFeatures(text: string): Schemas["FeatureIn"][] {
  return text
    .split("\n")
    .map((line) => line.trim().split(/\s+/))
    .filter((parts) => parts[0])
    .map(([product_slug, feature, limit = "-", period = "none"]) => {
      const number = Number(limit);
      if (!product_slug || !feature || !["none", "day", "month"].includes(period) || (limit !== "-" && limit !== "x" && !(Number.isInteger(number) && number >= 0))) {
        throw Object.assign(new Error("each line needs: product feature limit period"), { code: "invalid_request", requestId: "" });
      }
      return { product_slug, feature, enabled: limit !== "x", limit_value: limit === "-" || limit === "x" ? null : number, period: period as "none" | "day" | "month" };
    });
}
export const writeFeatures = (features: Schemas["FeatureOut"][] = []) =>
  features.map((f) => `${f.product_slug} ${f.feature} ${f.enabled === false ? "x" : (f.limit_value ?? "-")} ${f.period}`).join("\n");

export function Plans() {
  const { t, name, date, num } = useLanguage();
  const plans = useApi<Schemas["PlanOut"][]>("/v1/admin/plans");
  const promotions = useApi<Schemas["PromotionOut"][]>("/v1/admin/promotions");
  return (
    <>
      <h1>{t("پلن‌ها و کدهای هدیه", "Plans and promotions")}</h1>
      <Show of={plans}>
        {(rows) =>
          rows.map((plan) => (
            <Card key={plan.code} title={`${name(plan)} (${plan.code})`}>
              <Form
                keep
                fields={[
                  { name: "name_fa", label: t("نام فارسی", "Persian name"), value: plan.name_fa, required: true },
                  { name: "name_en", label: t("نام انگلیسی", "English name"), value: plan.name_en, required: true },
                  { name: "monthly_credits", label: t("اعتبار ماهانه", "Monthly credits"), type: "number", min: 0, value: plan.monthly_credits, required: true },
                  { name: "rank", label: t("رتبه", "Rank"), type: "number", min: 0, value: plan.rank, required: true },
                  { name: "public", label: t("برای همه دیده شود", "Visible to everybody"), type: "checkbox", value: plan.public },
                  {
                    name: "features", label: t("امکانات", "Features"), type: "textarea", value: writeFeatures(plan.features),
                    hint: t("هر خط: محصول (یا *)، امکان، سقف (- نامحدود، x بسته)، دوره (none، day، month). نمونه: academy exports 20 month", "One per line: product (or *), feature, limit (- unlimited, x not included), period (none, day, month). Example: academy exports 20 month"),
                  },
                ]}
                button={t("ذخیره", "Save")}
                submit={async (values) => {
                  await api("PUT", `/v1/admin/plans/${plan.code}`, { body: { ...values, features: readFeatures(values.features ?? "") } });
                  await plans.reload();
                }}
              />
            </Card>
          ))
        }
      </Show>
      <Card title={t("کدهای هدیه", "Promotion codes")}>
        <Show of={promotions}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.code}
              columns={[
                { head: t("کد", "Code"), cell: (row) => <code>{row.code}</code> },
                { head: t("اعتبار", "Credits"), end: true, cell: (row) => num(row.credits ?? 0) },
                { head: t("پلن", "Plan"), cell: (row) => row.plan_code ?? "—" },
                { head: t("استفاده", "Used"), end: true, cell: (row) => `${num(row.redeemed)}${row.max_redemptions ? ` / ${num(row.max_redemptions)}` : ""}` },
                { head: t("تا", "Until"), cell: (row) => date(row.ends_at) },
                {
                  head: "",
                  cell: (row) =>
                    row.active && (
                      <Action
                        run={async () => {
                          await api("DELETE", `/v1/admin/promotions/${encodeURIComponent(row.code)}`);
                          await promotions.reload();
                        }}
                      >
                        {t("پایان دادن", "End")}
                      </Action>
                    ),
                },
              ]}
            />
          )}
        </Show>
        <Fold title={t("کد جدید", "New code")}>
          <Form
            fields={[
              { name: "code", label: t("کد", "Code"), required: true },
              { name: "credits", label: t("اعتبار", "Credits"), type: "number", min: 0, value: 0, required: true },
              { name: "plan_code", label: t("پلن", "Plan"), options: [["", "—"], ...(plans.data ?? []).filter((plan) => plan.code !== "free").map((plan) => [plan.code, name(plan)] as [string, string])] },
              { name: "days", label: t("مدت پلن (روز)", "Days of the plan"), type: "number", min: 1, value: 30, required: true },
              { name: "max_redemptions", label: t("حداکثر استفاده", "Maximum uses"), type: "number", min: 1 },
              { name: "ends_at", label: t("تا", "Until"), type: "datetime-local" },
            ]}
            button={t("ساخت", "Create")}
            submit={async (values) => {
              await api("POST", "/v1/admin/promotions", { body: values });
              await promotions.reload();
            }}
          />
        </Fold>
      </Card>
    </>
  );
}

export function StatusDesk() {
  const { t, name, date } = useLanguage();
  const state = useStateName();
  const components = useApi<Schemas["ComponentOut"][]>("/v1/admin/status/components");
  const incidents = useApi<Schemas["IncidentOut"][]>("/v1/admin/status/incidents");
  const windows = useApi<Schemas["MaintenanceOut"][]>("/v1/admin/status/maintenance");
  const products = useApi<Product[]>("/v1/admin/products");
  const which = { name: "components", label: t("بخش‌ها (شناسه، با فاصله)", "Components (slugs, separated by spaces)"), type: "lines" as const };
  return (
    <>
      <h1>{t("وضعیت سرویس‌ها", "Service status")}</h1>
      <Card title={t("بخش‌ها", "Components")}>
        <Show of={components}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.slug}
              columns={[
                { head: t("بخش", "Component"), cell: (row) => name(row) },
                { head: t("شناسه", "Slug"), cell: (row) => <code>{row.slug}</code> },
                { head: t("وضعیت", "State"), cell: (row) => <State of={row.state} /> },
                { head: t("آخرین بررسی", "Checked"), cell: (row) => date(row.checked_at ?? row.last_heartbeat_at, true) },
                {
                  head: "",
                  cell: (row) => (
                    <Action
                      kind="danger"
                      confirm={t(`«${name(row)}» حذف شود؟`, `Delete "${name(row)}"?`)}
                      run={async () => {
                        await api("DELETE", `/v1/admin/status/components/${row.slug}`);
                        await components.reload();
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
        <Fold title={t("ساخت یا تغییر بخش", "Add or change a component")}>
          <Form
            fields={[
              { name: "slug", label: t("شناسه", "Slug"), required: true },
              { name: "product_slug", label: t("محصول", "Product"), options: (products.data ?? []).map((product) => [product.slug, name(product)]) },
              { name: "name_fa", label: t("نام فارسی", "Persian name"), required: true },
              { name: "name_en", label: t("نام انگلیسی", "English name"), required: true },
              { name: "probe_url", label: t("آدرس بررسی (سرویس وب)", "Address to check (web service)"), type: "url" },
              { name: "heartbeat_seconds", label: t("ضربان هر چند ثانیه (ربات)", "Heartbeat every, seconds (bot)"), type: "number", min: 60 },
              { name: "public", label: t("در صفحه‌ی عمومی دیده شود", "Show on the public page"), type: "checkbox", value: true },
            ]}
            button={t("ذخیره", "Save")}
            submit={async ({ slug, ...body }) => {
              await api("PUT", `/v1/admin/status/components/${encodeURIComponent(slug)}`, { body });
              await components.reload();
            }}
          />
        </Fold>
      </Card>
      <Card title={t("رخدادها", "Incidents")}>
        <Show of={incidents}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.id}
              columns={[
                { head: t("عنوان", "Title"), cell: (row) => row.title },
                { head: t("اثر", "Impact"), cell: (row) => state(row.impact) },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.status} /> },
                { head: t("شروع", "Started"), cell: (row) => date(row.created_at, true) },
                {
                  head: "",
                  cell: (row) =>
                    row.status !== "resolved" && (
                      <Fold title={t("خبر تازه", "Update")}>
                        <Form
                          fields={[
                            { name: "status", label: t("وضعیت", "Status"), options: ["investigating", "identified", "monitoring", "resolved"].map((value) => [value, state(value)]) },
                            { name: "body", label: t("متن", "Text"), type: "textarea", required: true },
                          ]}
                          button={t("انتشار", "Publish")}
                          submit={async (body) => {
                            await api("POST", `/v1/admin/status/incidents/${row.id}/updates`, { body });
                            await incidents.reload();
                          }}
                        />
                      </Fold>
                    ),
                },
              ]}
            />
          )}
        </Show>
        <Fold title={t("رخداد جدید", "New incident")}>
          <Form
            fields={[
              { name: "title", label: t("عنوان", "Title"), required: true },
              { name: "body", label: t("متن", "Text"), type: "textarea", required: true },
              { name: "impact", label: t("اثر", "Impact"), options: ["minor", "major", "critical"].map((value) => [value, state(value)]) },
              which,
              { name: "public", label: t("در صفحه‌ی عمومی دیده شود", "Show on the public page"), type: "checkbox", value: true },
            ]}
            button={t("انتشار", "Publish")}
            submit={async (body) => {
              await api("POST", "/v1/admin/status/incidents", { body });
              await incidents.reload();
            }}
          />
        </Fold>
      </Card>
      <Card title={t("تعمیرات برنامه‌ریزی‌شده", "Planned maintenance")}>
        <Show of={windows}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.id}
              columns={[
                { head: t("عنوان", "Title"), cell: (row) => row.title },
                { head: t("از", "From"), cell: (row) => date(row.starts_at, true) },
                { head: t("تا", "To"), cell: (row) => date(row.ends_at, true) },
                {
                  head: "",
                  cell: (row) => (
                    <Action
                      run={async () => {
                        await api("DELETE", `/v1/admin/status/maintenance/${row.id}`);
                        await windows.reload();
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
        <Fold title={t("تعمیر جدید", "New maintenance")}>
          <Form
            fields={[
              { name: "title", label: t("عنوان", "Title"), required: true },
              which,
              { name: "starts_at", label: t("از", "From"), type: "datetime-local", required: true },
              { name: "ends_at", label: t("تا", "To"), type: "datetime-local", required: true },
            ]}
            button={t("ثبت", "Schedule")}
            submit={async (body) => {
              await api("POST", "/v1/admin/status/maintenance", { body });
              await windows.reload();
            }}
          />
        </Fold>
      </Card>
    </>
  );
}

/** Every day of the range gets a point: a day without events is a zero, not a gap that the line hides. */
export function fillDays(rows: { day: string; value: number }[], days: number, today = new Date()): { day: string; value: number }[] {
  const values = new Map(rows.map((row) => [row.day, row.value]));
  return Array.from({ length: days }, (_, index) => {
    const day = new Date(today.getTime() - (days - 1 - index) * 86_400_000).toISOString().slice(0, 10);
    return { day, value: values.get(day) ?? 0 };
  });
}

export function Analytics() {
  const { t, name, num } = useLanguage();
  const products = useApi<Product[]>("/v1/admin/products");
  const [chosen, setChosen] = useState("");
  const [days, setDays] = useState(30);
  const slug = chosen || products.data?.[0]?.slug;
  return (
    <>
      <h1>{t("آمار", "Analytics")}</h1>
      <div className="filters">
        <label>
          {t("بازه", "Range")}
          <select value={days} onChange={(event) => setDays(Number(event.target.value))}>
            {[7, 30, 90].map((value) => (
              <option key={value} value={value}>
                {t(`${num(value)} روز گذشته`, `Last ${value} days`)}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t("محصول", "Product")}
          <select value={slug} onChange={(event) => setChosen(event.target.value)}>
            {products.data?.map((product) => (
              <option key={product.slug} value={product.slug}>
                {name(product)}
              </option>
            ))}
          </select>
        </label>
      </div>
      <Problem error={products.error} />
      {slug && <ProductAnalytics key={slug} slug={slug} days={days} />}
    </>
  );
}

function EventLines({ metrics, days }: { metrics: Schemas["Metric"][]; days: number }) {
  const { t } = useLanguage();
  const names = [...new Set(metrics.map((metric) => metric.name))].sort();
  if (!names.length) return <p className="muted">{t("هنوز رویدادی نرسیده است.", "No events have arrived yet.")}</p>;
  return names.map((event) => (
    <DayLine key={event} title={event === "*" ? t("همه‌ی رویدادها", "All events") : event} points={fillDays(metrics.filter((m) => m.name === event).map((m) => ({ day: m.day, value: m.events })), days)} />
  ));
}

function ProductAnalytics({ slug, days }: { slug: string; days: number }) {
  const { t, num, date } = useLanguage();
  const path = `/v1/admin/analytics/${slug}`;
  const metrics = useApi<Schemas["Metric"][]>(`${path}/metrics`, { days });
  const retention = useApi<Schemas["Cohort"][]>(`${path}/retention`);
  const definitions = useApi<Schemas["DefinitionOut"][]>(`${path}/definitions`);
  return (
    <>
      <Card title={t("رویداد در روز", "Events per day")}>
        <p className="muted">{t("شمارش‌ها هر ساعت به‌روز می‌شوند.", "Counts are updated every hour.")}</p>
        <Show of={metrics}>{(rows) => <EventLines metrics={rows} days={days} />}</Show>
      </Card>
      <Card title={t("بازگشت کاربران هر هفته", "Weekly retention")}>
        <Show of={retention}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.week}
              columns={[
                { head: t("هفته‌ی شروع", "First week"), cell: (row) => date(row.week) },
                { head: t("کاربر", "Users"), end: true, cell: (row) => num(row.size) },
                ...Array.from({ length: Math.max(0, ...rows.map((row) => row.returned.length)) }, (_, week) => ({
                  head: t(`هفته ${num(week)}`, `Week ${week}`),
                  end: true,
                  cell: (row: Schemas["Cohort"]) => (row.returned[week] === undefined || !row.size ? "" : `${num(Math.round((100 * row.returned[week]) / row.size))}٪`),
                })),
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("رویدادهای مجاز", "Accepted events")}>
        <Show of={definitions}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.name}
              columns={[
                { head: t("نام", "Name"), cell: (row) => <code dir="ltr">{row.name}</code> },
                { head: t("شرح", "Description"), cell: (row) => row.description },
                { head: t("ویژگی‌ها", "Properties"), cell: (row) => <code dir="ltr">{Object.keys(row.properties ?? {}).join(", ")}</code> },
              ]}
            />
          )}
        </Show>
        <Fold title={t("تعریف رویداد", "Define an event")}>
          <Form
            fields={[
              { name: "name", label: t("نام (مانند lesson_finished)", "Name (such as lesson_finished)"), required: true },
              { name: "description", label: t("شرح", "Description"), required: true },
              {
                name: "properties", label: t("ویژگی‌ها", "Properties"), type: "lines",
                hint: t("هر خط: نام=integer یا نام=boolean یا نام=گزینه۱|گزینه۲. متن آزاد پذیرفته نمی‌شود تا داده‌ی شخصی وارد آمار نشود.", "One per line: name=integer, name=boolean or name=one|two. Free text is not accepted, so personal data cannot enter the statistics."),
              },
            ]}
            button={t("ذخیره", "Save")}
            submit={async ({ name: event, description, properties }) => {
              const parsed = Object.fromEntries((properties as string[]).map((line) => {
                const [key = "", type = ""] = line.split("=");
                return [key, type === "integer" || type === "boolean" ? type : type.split("|").filter(Boolean)];
              }));
              await api("PUT", `${path}/definitions/${encodeURIComponent(event)}`, { body: { description, properties: parsed } });
              await definitions.reload();
            }}
          />
        </Fold>
      </Card>
    </>
  );
}

export function Applications() {
  const { t, date } = useLanguage();
  const [status, setStatus] = useState("in_review");
  const apps = usePages<Schemas["AdminApplicationOut"]>("/v1/admin/applications", { status: status || undefined });
  const state = useStateName();
  return (
    <>
      <h1>{t("برنامه‌های بیرونی", "Outside applications")}</h1>
      <div className="filters">
        <label>
          {t("وضعیت", "Status")}
          <select value={status} onChange={(event) => setStatus(event.target.value)}>
            <option value="">{t("همه", "All")}</option>
            {["in_review", "sandbox", "live", "suspended"].map((value) => (
              <option key={value} value={value}>
                {state(value)}
              </option>
            ))}
          </select>
        </label>
      </div>
      <Show of={apps}>
        {(rows) =>
          rows.length === 0 ? <p className="muted">{t("چیزی برای نمایش نیست.", "Nothing here yet.")}</p> : rows.map((app) => (
            <Card key={app.id} title={app.name} actions={<State of={app.status} />}>
              <p dir="auto">{app.description}</p>
              <p className="muted">
                {date(app.created_at)} · <Link to={`/admin/users/${app.owner_id}`}>{t("سازنده", "Owner")}</Link>
                {[app.homepage_url, app.privacy_url].filter((url): url is string => !!url && /^https?:/.test(url)).map((url) => (
                  <span key={url}>
                    {" · "}<a href={url} rel="noreferrer noopener" target="_blank" dir="ltr">{url}</a>
                  </span>
                ))}
              </p>
              <Fold title={t("تصمیم", "Decide")}>
                <Form
                  fields={[
                    { name: "decision", label: t("تصمیم", "Decision"), options: [["approve", t("تأیید", "Approve")], ["send_back", t("برگشت برای اصلاح", "Send back")], ["suspend", t("تعلیق", "Suspend")]] },
                    { name: "note", label: t("یادداشت برای سازنده", "Note to the owner"), type: "textarea" },
                  ]}
                  button={t("ثبت", "Record")}
                  submit={async ({ decision, note }) => {
                    await api("POST", `/v1/admin/applications/${app.id}/review`, { body: { decision, note: note ?? "" } });
                    await apps.reload();
                  }}
                />
              </Fold>
            </Card>
          ))
        }
      </Show>
    </>
  );
}

export function Audit() {
  const { t, date } = useLanguage();
  const [filter, setFilter] = useState<Record<string, string | undefined>>({});
  const log = usePages<Schemas["AuditOut"]>("/v1/admin/audit", filter);
  return (
    <>
      <h1>{t("گزارش کارهای مدیریتی", "Audit log")}</h1>
      <Card>
        <Fold title={t("جست‌وجو", "Search")}>
          <Form
            keep
            fields={[
              { name: "action", label: t("کار", "Action"), hint: t("کامل، یا یک گروه با نقطه در آخر، مثل user.", "Exact, or a group with a dot at the end, such as user.") },
              { name: "actor_id", label: t("شناسه‌ی انجام‌دهنده", "Id of who did it") },
              { name: "target_id", label: t("شناسه‌ی هدف", "Id of the target") },
              { name: "since", label: t("از", "From"), type: "datetime-local" },
              { name: "until", label: t("تا", "To"), type: "datetime-local" },
            ]}
            button={t("جست‌وجو", "Search")}
            submit={async (values) => setFilter(Object.fromEntries(Object.entries(values).map(([key, value]) => [key, value ?? undefined])))}
          />
        </Fold>
        <Show of={log}>
          {(rows) => (
            <Table
              rows={rows}
              more={log.loadMore}
              id={(row) => row.id}
              columns={[
                { head: t("زمان", "Time"), cell: (row) => date(row.created_at, true) },
                { head: t("کار", "Action"), cell: (row) => <code dir="ltr">{row.action}</code> },
                { head: t("چه کسی", "Who"), cell: (row) => (row.actor_kind === "user" ? <Link to={`/admin/users/${row.actor_id}`}>{row.actor_id.slice(-8)}</Link> : row.actor_kind) },
                { head: t("روی", "Target"), cell: (row) => <code dir="ltr">{`${row.target_type} ${row.target_id}`}</code> },
                { head: t("جزئیات", "Details"), cell: (row) => <code dir="ltr">{JSON.stringify(row.details)}</code> },
                { head: t("دلیل", "Reason"), cell: (row) => <span dir="auto">{row.note}</span> },
              ]}
            />
          )}
        </Show>
      </Card>
    </>
  );
}
