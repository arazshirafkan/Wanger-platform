import { randomToken } from "@sdk/crypto.ts";
import { useState } from "react";

import { api, type Schemas, useApi, usePages } from "../lib/api.ts";
import { useLanguage } from "../lib/i18n.tsx";
import { Link } from "../lib/router.tsx";
import { Action, Card, Fold, Form, Show, State, Table, Tile, useStateName, type Values } from "../lib/ui.tsx";
import { openFile, Transactions, useProductNames } from "../user/pages.tsx";

interface UserDetail {
  second_factor: boolean;
  id: string;
  email: string | null;
  display_name: string;
  status: string;
  created_at: string;
  providers: string[];
  products: { product: string; blocked: boolean }[];
  roles: { role: string; product: string | null }[];
}

export function Users() {
  const { t, date } = useLanguage();
  const [q, setQ] = useState("");
  const users = usePages<Schemas["AdminUser"]>("/v1/admin/users", { q: q || undefined });
  return (
    <>
      <h1>{t("کاربران", "Users")}</h1>
      <Card>
        <Form keep fields={[{ name: "q", label: t("ایمیل، نام یا شناسه", "E-mail, name or id"), value: q }]} button={t("جستجو", "Search")} submit={async (values) => setQ(values.q ?? "")} />
      </Card>
      <Card>
        <Show of={users}>
          {(rows) => (
            <Table
              rows={rows}
              more={users.loadMore}
              id={(row) => row.id}
              columns={[
                { head: t("کاربر", "User"), cell: (row) => <Link to={`/admin/users/${row.id}`}>{row.email ?? (row.display_name || row.id)}</Link> },
                { head: t("نام", "Name"), cell: (row) => row.display_name },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.status} /> },
                { head: t("عضویت", "Joined"), cell: (row) => date(row.created_at) },
              ]}
            />
          )}
        </Show>
      </Card>
    </>
  );
}

export function User({ id }: { id: string }) {
  const { t, lang, name, num, date } = useLanguage();
  const path = `/v1/admin/users/${encodeURIComponent(id)}`;
  const user = useApi<UserDetail>(path);
  const billing = useApi<Schemas["BillingOut"]>(`${path}/billing`);
  const flow = usePages<Schemas["TransactionOut"]>(`${path}/credits/transactions`);
  const plans = useApi<Schemas["PlanOut"][]>("/v1/admin/plans");
  const mail = useApi<Schemas["MailState"]>(`${path}/mail`);
  const product = useProductNames();
  const send = async (method: string, suffix: string, body?: Values) => {
    await api(method, path + suffix, { body });
    await Promise.all([user.reload(), billing.reload(), flow.reload(), mail.reload()]);
  };
  const reason = { name: "reason", label: t("دلیل (در گزارش ثبت می‌شود)", "Reason (goes to the audit log)"), required: true };
  return (
    <Show of={user}>
      {(person) => (
        <>
          <h1 dir="auto">{person.email ?? person.display_name}</h1>
          <Card title={<State of={person.status} />}>
            <p>
              {t("شناسه", "Id")}: <code>{person.id}</code> · {t("عضو از", "joined")} {date(person.created_at)} · {t("ورود با", "signs in with")}{" "}
              {[...person.providers, !person.providers.includes("google") && person.email && "e-mail"].filter(Boolean).join(", ")}
            </p>
            <Fold title={person.status === "active" ? t("تعلیق حساب", "Suspend account") : t("فعال کردن حساب", "Reactivate account")}>
              <Form fields={[reason]} button={t("تأیید", "Confirm")} submit={(values) => send("PUT", "/status", { ...values, status: person.status === "active" ? "suspended" : "active" })} />
            </Fold>
            {person.second_factor && (
              <Fold title={t("حذف ورود دومرحله‌ای (گوشی گم‌شده)", "Remove two-step verification (lost phone)")}>
                <p>{t("اول مطمئن شوید که خود صاحب حساب این را خواسته است.", "First make sure that the owner of the account is asking.")}</p>
                <Form fields={[reason]} button={t("تأیید", "Confirm")} submit={(values) => send("POST", "/second-factor/reset", values)} />
              </Fold>
            )}
            {mail.data?.blocked && (
              <p>
                {mail.data.blocked === "bounced" ? t("ایمیل این کاربر برگشت خورده است.", "Mail to this person bounced.") : t("این کاربر ایمیل ما را هرزنامه اعلام کرده است.", "This person marked our mail as spam.")}{" "}
                <Action confirm={t("دوباره ایمیل فرستاده شود؟", "Send mail again?")} run={() => send("DELETE", "/mail")}>
                  {t("ارسال دوباره‌ی ایمیل", "Allow mail again")}
                </Action>
              </p>
            )}
          </Card>
          <Card title={t("پلن و اعتبار", "Plan and credits")}>
            <Show of={billing}>
              {(data) => (
                <div className="tiles">
                  <Tile label={t("پلن", "Plan")} value={lang === "fa" ? data.plan_name_fa : data.plan_name_en} />
                  <Tile label={t("اعتبار", "Credits")} value={num(data.credits)} />
                  <Tile label={t("پایان دوره", "Period ends")} value={date(data.subscription?.period_end)} />
                </div>
              )}
            </Show>
            <Fold title={t("دادن پلن", "Grant a plan")}>
              <Form
                fields={[
                  { name: "plan_code", label: t("پلن", "Plan"), options: (plans.data ?? []).filter((plan) => plan.code !== "free").map((plan) => [plan.code, name(plan)]) },
                  { name: "days", label: t("چند روز (خالی: بی‌پایان)", "Days (empty: no end)"), type: "number", min: 1 },
                  reason,
                ]}
                button={t("ثبت", "Grant")}
                submit={(values) => send("POST", "/subscription", values)}
              />
              {billing.data?.subscription && (
                <Action kind="danger" confirm={t("پلن همین حالا تمام شود؟", "End the plan now?")} run={() => send("DELETE", "/subscription")}>
                  {t("پایان پلن", "End plan")}
                </Action>
              )}
            </Fold>
            <Fold title={t("تغییر اعتبار", "Adjust credits")}>
              <Form
                fields={[
                  { name: "amount", label: t("مقدار (منفی برای کم کردن)", "Amount (negative to take away)"), type: "number", required: true },
                  { name: "expires_in_days", label: t("اعتبار چند روز بماند", "Expires in days"), type: "number", min: 1 },
                  reason,
                ]}
                button={t("ثبت", "Record")}
                submit={(values) => send("POST", "/credits", { ...values, idempotency_key: randomToken() })}
              />
            </Fold>
            <Fold title={t("گردش اعتبار", "Credit history")}>
              <Show of={flow}>{(rows) => <Transactions rows={rows} more={flow.loadMore} />}</Show>
            </Fold>
            <Fold title={t("استثنا برای یک امکان", "Exception for one feature")}>
              <Form
                fields={[
                  { name: "product", label: t("محصول (یا *)", "Product (or *)"), required: true, value: "*" },
                  { name: "feature", label: t("امکان", "Feature"), required: true },
                  { name: "enabled", label: t("مجاز", "Allowed"), type: "checkbox", value: true },
                  { name: "limit_value", label: t("سقف (خالی: نامحدود)", "Limit (empty: unlimited)"), type: "number", min: 0 },
                  { name: "period", label: t("دوره", "Period"), options: [["none", t("کل", "Total")], ["day", t("روز", "Day")], ["month", t("ماه", "Month")]] },
                  { name: "expires_at", label: t("تا", "Until"), type: "datetime-local" },
                  reason,
                ]}
                button={t("ثبت", "Record")}
                submit={({ product: slug, feature, ...body }) => send("PUT", `/entitlements/${encodeURIComponent(slug)}/${encodeURIComponent(feature)}`, body)}
              />
            </Fold>
          </Card>
          <Card title={t("محصول‌ها", "Products")}>
            <Table
              rows={person.products}
              id={(row) => row.product}
              columns={[
                { head: t("محصول", "Product"), cell: (row) => product(row.product) },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.blocked ? "blocked" : "active"} /> },
                {
                  head: "",
                  cell: (row) => (
                    <Fold title={row.blocked ? t("رفع مسدودی", "Unblock") : t("مسدود کردن", "Block")}>
                      <Form fields={[reason]} button={t("تأیید", "Confirm")} submit={(values) => send("PUT", `/products/${row.product}`, { ...values, blocked: !row.blocked })} />
                    </Fold>
                  ),
                },
              ]}
            />
          </Card>
          <Card title={t("نقش‌ها", "Roles")}>
            <Table
              rows={person.roles}
              id={(row) => `${row.role}:${row.product}`}
              columns={[
                { head: t("نقش", "Role"), cell: (row) => row.role },
                { head: t("محدوده", "Scope"), cell: (row) => (row.product ? product(row.product) : t("همه", "Everything")) },
                {
                  head: "",
                  cell: (row) => (
                    <Action
                      kind="danger"
                      confirm={t(`نقش ${row.role} گرفته شود؟`, `Remove the role ${row.role}?`)}
                      run={async () => {
                        await api("DELETE", `${path}/roles/${row.role}`, { query: { product: row.product ?? undefined } });
                        await user.reload();
                      }}
                    >
                      {t("گرفتن", "Remove")}
                    </Action>
                  ),
                },
              ]}
            />
            <Fold title={t("دادن نقش", "Give a role")}>
              <Form
                fields={[
                  { name: "role", label: t("نقش", "Role"), options: ["support", "analyst", "admin", "owner"].map((role) => [role, role]) },
                  { name: "product", label: t("فقط برای یک محصول (خالی: همه)", "Only for one product (empty: all)") },
                ]}
                button={t("ثبت", "Give")}
                submit={(values) => send("POST", "/roles", values)}
              />
            </Fold>
          </Card>
        </>
      )}
    </Show>
  );
}

export function Desk() {
  const { t, date } = useLanguage();
  const state = useStateName();
  const product = useProductNames();
  const [status, setStatus] = useState("open");
  const [mine, setMine] = useState(false);
  const tickets = usePages<Schemas["StaffTicketOut"]>("/v1/admin/tickets", { status: status || undefined, mine: mine || undefined });
  return (
    <>
      <h1>{t("میز پشتیبانی", "Support desk")}</h1>
      <div className="filters">
        <label>
          {t("وضعیت", "Status")}
          <select value={status} onChange={(event) => setStatus(event.target.value)}>
            <option value="">{t("همه", "All")}</option>
            {["open", "waiting_for_user", "resolved", "closed"].map((value) => (
              <option key={value} value={value}>
                {state(value)}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t("فقط تیکت‌های من", "Only mine")}
          <input type="checkbox" checked={mine} onChange={(event) => setMine(event.target.checked)} />
        </label>
      </div>
      <Card>
        <Show of={tickets}>
          {(rows) => (
            <Table
              rows={rows}
              more={tickets.loadMore}
              id={(row) => row.id}
              columns={[
                { head: t("موضوع", "Subject"), cell: (row) => <Link to={`/admin/tickets/${row.id}`}>{`#${row.number} ${row.subject}`}</Link> },
                { head: t("نوع", "Kind"), cell: (row) => state(row.kind) },
                { head: t("محصول", "Product"), cell: (row) => product(row.product_slug) },
                { head: t("اولویت", "Priority"), cell: (row) => <State of={row.priority} /> },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.status} /> },
                { head: t("آخرین تغییر", "Updated"), cell: (row) => date(row.updated_at, true) },
              ]}
            />
          )}
        </Show>
      </Card>
    </>
  );
}

export function DeskTicket({ id }: { id: string }) {
  const { t, date } = useLanguage();
  const state = useStateName();
  const path = `/v1/admin/tickets/${encodeURIComponent(id)}`;
  const ticket = useApi<Schemas["StaffTicketDetail"]>(path);
  const change = async (body: Values) => {
    await api("PATCH", path, { body });
    await ticket.reload();
  };
  return (
    <Show of={ticket}>
      {(data) => (
        <>
          <h1 dir="auto">
            #{data.number} {data.subject}
          </h1>
          <Card
            title={
              <>
                <State of={data.status} /> <Link to={`/admin/users/${data.user_id}`}>{data.user_name || t("کاربر", "User")}</Link>
              </>
            }
            actions={
              <>
                <Action run={() => change({ assign_to_me: true })}>{t("با من", "Take it")}</Action>
                <Action run={() => change({ status: "resolved" })}>{t("حل شد", "Resolve")}</Action>
                <Action run={() => change({ status: "closed" })}>{t("بستن", "Close")}</Action>
              </>
            }
          >
            {data.messages.map((message) => (
              <div key={message.id} className={`message ${message.internal ? "internal" : message.author_kind === "user" ? "" : "staff"}`}>
                <small>
                  {message.internal ? t("یادداشت داخلی", "Internal note") : message.author_kind === "user" ? t("کاربر", "User") : t("پشتیبانی", "Support")} · {date(message.created_at, true)}
                </small>
                <div dir="auto">{message.body}</div>
              </div>
            ))}
            {data.attachments.map((item) => (
              <Action key={item.id} run={() => openFile(`${path}/attachments/${item.id}`, item.filename)}>
                {item.filename}
              </Action>
            ))}
          </Card>
          <Card title={t("پاسخ", "Reply")}>
            <Form
              fields={[
                { name: "body", label: t("متن", "Message"), type: "textarea", required: true },
                { name: "internal", label: t("یادداشت داخلی؛ کاربر نمی‌بیند", "Internal note; the user does not see it"), type: "checkbox" },
              ]}
              button={t("ارسال", "Send")}
              submit={async (values) => {
                await api("POST", `${path}/messages`, { body: values });
                await ticket.reload();
              }}
            />
          </Card>
          <Card title={t("اولویت", "Priority")}>
            <Form
              keep
              fields={[{ name: "priority", label: t("اولویت", "Priority"), value: data.priority, options: ["low", "normal", "high", "urgent"].map((value) => [value, state(value)]) }]}
              button={t("ذخیره", "Save")}
              submit={change}
            />
          </Card>
        </>
      )}
    </Show>
  );
}
