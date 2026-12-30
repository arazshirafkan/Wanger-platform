import { useState } from "react";

import { api, PLATFORM, type Schemas, useApi, usePages } from "../lib/api.ts";
import { useLanguage } from "../lib/i18n.tsx";
import { Link, navigate } from "../lib/router.tsx";
import { Action, Card, Fold, Form, Problem, Show, State, Table, Tile, useStateName } from "../lib/ui.tsx";

export function useProductNames(): (slug: string) => string {
  const { name } = useLanguage();
  const products = useApi<Schemas["PublicProduct"][]>("/v1/products");
  return (slug) => {
    const found = products.data?.find((product) => product.slug === slug);
    return found ? name(found) : slug;
  };
}

export function Overview() {
  const { t, lang, num, date } = useLanguage();
  const billing = useApi<Schemas["BillingOut"]>("/v1/me/billing");
  const limits = useApi<Schemas["EntitlementOut"][]>("/v1/me/entitlements");
  const flow = usePages<Schemas["TransactionOut"]>("/v1/me/credits/transactions");
  return (
    <>
      <h1>{t("پلن و اعتبار", "Plan and credits")}</h1>
      <Show of={billing}>
        {(data) => (
          <>
            <div className="tiles">
              <Tile label={t("پلن", "Plan")} value={lang === "fa" ? data.plan_name_fa : data.plan_name_en} />
              <Tile label={t("اعتبار باقی‌مانده", "Credits left")} value={num(data.credits)} />
              {data.subscription?.period_end && <Tile label={t("پایان دوره", "Period ends")} value={date(data.subscription.period_end)} />}
            </div>
            {data.subscription && !data.subscription.cancel_at_period_end && (
              <p>
                <Action
                  confirm={t("اشتراک در پایان دوره تمام شود؟", "End the subscription when the period is over?")}
                  run={async () => {
                    await api("POST", "/v1/me/subscription/cancel");
                    await billing.reload();
                  }}
                >
                  {t("لغو اشتراک", "Cancel subscription")}
                </Action>
              </p>
            )}
            {data.subscription?.cancel_at_period_end && <p className="muted">{t("اشتراک تمدید نمی‌شود.", "The subscription will not renew.")}</p>}
          </>
        )}
      </Show>
      <Card title={t("کد هدیه", "Promotion code")}>
        <Form
          fields={[{ name: "code", label: t("کد", "Code"), required: true }]}
          button={t("ثبت کد", "Redeem")}
          submit={async (values) => {
            await api("POST", "/v1/me/promotions/redeem", { body: values });
            await Promise.all([billing.reload(), flow.reload(), limits.reload()]);
          }}
        />
      </Card>
      <Card title={t("سهمیه‌ها", "Limits")}>
        <Show of={limits}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.feature}
              columns={[
                { head: t("امکان", "Feature"), cell: (row) => row.feature },
                { head: t("مصرف", "Used"), end: true, cell: (row) => num(row.used) },
                { head: t("سقف", "Limit"), end: true, cell: (row) => (row.limit === null ? t("نامحدود", "Unlimited") : num(row.limit)) },
                { head: t("شروع دوباره", "Resets"), cell: (row) => date(row.resets_at, true) },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("گردش اعتبار", "Credit history")}>
        <Show of={flow}>{(rows) => <Transactions rows={rows} more={flow.loadMore} />}</Show>
      </Card>
    </>
  );
}

export function Transactions({ rows, more }: { rows: Schemas["TransactionOut"][]; more?: () => Promise<void> }) {
  const { t, num, date } = useLanguage();
  return (
    <Table
      rows={rows}
      more={more}
      id={(row) => row.id}
      columns={[
        { head: t("زمان", "Time"), cell: (row) => date(row.created_at, true) },
        { head: t("نوع", "Kind"), cell: (row) => row.kind },
        { head: t("بابت", "For"), cell: (row) => `${row.source}${row.feature ? ` / ${row.feature}` : ""}` },
        { head: t("مقدار", "Amount"), end: true, cell: (row) => <span dir="ltr">{num(row.amount)}</span> },
        { head: t("مانده", "Balance"), end: true, cell: (row) => num(row.balance_after) },
      ]}
    />
  );
}

const CATEGORIES: Record<string, [string, string]> = { security: ["امنیتی", "Security"], transactional: ["پلن و سفارش", "Plan and orders"], reminder: ["یادآوری", "Reminders"], social: ["اجتماعی", "Social"], marketing: ["خبر و پیشنهاد", "News and offers"] };
const CHANNELS: Record<string, [string, string]> = { email: ["ایمیل", "E-mail"], telegram: ["تلگرام", "Telegram"], web_push: ["مرورگر", "Browser"] };

export function Notifications() {
  const { t, date } = useLanguage();
  const inbox = usePages<Schemas["InboxItem"]>("/v1/me/notifications");
  const product = useProductNames();
  const read = async (id?: string) => {
    await api("POST", "/v1/me/notifications/read", { query: { notification_id: id } });
    await inbox.reload();
  };
  return (
    <>
      <h1>{t("اعلان‌ها", "Notifications")}</h1>
      <Card title={t("صندوق", "Inbox")} actions={<Action run={() => read()}>{t("همه خوانده شد", "Mark all as read")}</Action>}>
        <Show of={inbox}>
          {(rows) => (
            <Table
              rows={rows}
              more={inbox.loadMore}
              id={(row) => row.id}
              columns={[
                {
                  head: t("پیام", "Message"),
                  cell: (row) => (
                    <>
                      <div className={row.read_at ? undefined : "unread"} dir="auto">{row.title}</div>
                      <div dir="auto">{row.body}</div>
                      {row.link && (
                        <a href={row.link} rel="noreferrer noopener" target="_blank">
                          {t("باز کردن", "Open")}
                        </a>
                      )}
                    </>
                  ),
                },
                { head: t("محصول", "Product"), cell: (row) => product(row.product_slug) },
                { head: t("زمان", "Time"), cell: (row) => date(row.send_at, true) },
                { head: "", cell: (row) => !row.read_at && <Action run={() => read(row.id)}>{t("خواندم", "Mark read")}</Action> },
              ]}
            />
          )}
        </Show>
      </Card>
      <Preferences />
      <BrowserPush />
    </>
  );
}

function Preferences() {
  const { t } = useLanguage();
  const preferences = useApi<Record<string, Record<string, boolean>>>("/v1/me/notification-preferences");
  const [error, setError] = useState<unknown>();
  return (
    <Card title={t("چه چیزی از کجا برسد", "What reaches you, and where")}>
      <Problem error={error} />
      <Show of={preferences}>
        {(data) => (
          <Table
            rows={Object.entries(data)}
            id={([category]) => category}
            columns={[
              { head: t("موضوع", "Topic"), cell: ([category]) => t(...(CATEGORIES[category] ?? [category, category])) },
              ...Object.entries(CHANNELS).map(([channel, names]) => ({
                head: t(...names),
                cell: ([category, enabled]: [string, Record<string, boolean>]) => (
                  <input
                    type="checkbox"
                    aria-label={`${category} ${channel}`}
                    checked={enabled[channel] ?? false}
                    disabled={category === "security" && channel === "email"}
                    onChange={async (event) => {
                      setError(undefined);
                      try {
                        await api("PUT", "/v1/me/notification-preferences", { body: { category, channel, enabled: event.target.checked } });
                        await preferences.reload();
                      } catch (failure) {
                        setError(failure);
                      }
                    }}
                  />
                ),
              })),
            ]}
          />
        )}
      </Show>
    </Card>
  );
}

function BrowserPush() {
  const { t } = useLanguage();
  const key = useApi<{ public_key: string }>("/v1/push/public-key");
  if (!key.data || !("serviceWorker" in navigator) || !("PushManager" in window)) return null;
  const applicationServerKey = key.data.public_key;
  return (
    <Card title={t("اعلان در این مرورگر", "Notifications in this browser")}>
      <div className="actions">
        <Action
          run={async () => {
            if ((await Notification.requestPermission()) !== "granted") return;
            await navigator.serviceWorker.register("/sw.js");
            const worker = await navigator.serviceWorker.ready;
            const subscription = await worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey });
            const { endpoint, keys } = subscription.toJSON();
            await api("POST", "/v1/me/push-subscriptions", { body: { endpoint, keys } });
          }}
        >
          {t("روشن کردن", "Turn on")}
        </Action>
        <Action
          run={async () => {
            const worker = await navigator.serviceWorker.getRegistration("/sw.js");
            const subscription = await worker?.pushManager.getSubscription();
            if (!subscription) return;
            await api("DELETE", "/v1/me/push-subscriptions", { query: { endpoint: subscription.endpoint } });
            await subscription.unsubscribe();
          }}
        >
          {t("خاموش کردن", "Turn off")}
        </Action>
      </div>
    </Card>
  );
}

export function Tickets() {
  const { t, name, date } = useLanguage();
  const state = useStateName();
  const tickets = usePages<Schemas["TicketOut"]>("/v1/me/tickets");
  const categories = useApi<Schemas["CategoryOut"][]>("/v1/support/categories");
  const products = useApi<Schemas["PublicProduct"][]>("/v1/products");
  const product = useProductNames();
  return (
    <>
      <h1>{t("پشتیبانی", "Support")}</h1>
      <Card title={t("تیکت‌های من", "My tickets")}>
        <Show of={tickets}>
          {(rows) => (
            <Table
              rows={rows}
              more={tickets.loadMore}
              id={(row) => row.id}
              columns={[
                { head: t("موضوع", "Subject"), cell: (row) => <Link to={`/tickets/${row.id}`}>{`#${row.number} ${row.subject}`}</Link> },
                { head: t("محصول", "Product"), cell: (row) => product(row.product_slug) },
                { head: t("وضعیت", "Status"), cell: (row) => <State of={row.status} /> },
                { head: t("آخرین تغییر", "Updated"), cell: (row) => date(row.updated_at, true) },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("تیکت جدید", "New ticket")}>
        <Form
          fields={[
            { name: "product", label: t("محصول", "Product"), options: (products.data ?? []).map((p) => [p.slug, name(p)]) },
            { name: "kind", label: t("نوع", "Kind"), options: ["support", "bug", "feature", "feedback"].map((kind) => [kind, state(kind)]) },
            { name: "category", label: t("دسته", "Category"), options: [["", "—"], ...(categories.data ?? []).map((c) => [c.slug, name(c)] as [string, string])] },
            { name: "subject", label: t("عنوان", "Subject"), required: true },
            { name: "body", label: t("شرح", "Description"), type: "textarea", required: true, hint: t("رمز یا اطلاعات کارت ننویسید.", "Do not write passwords or card details.") },
          ]}
          button={t("ارسال", "Send")}
          submit={async (values) => {
            const made = await api<Schemas["TicketOut"]>("POST", "/v1/me/tickets", { body: values });
            navigate(`/tickets/${made.id}`);
          }}
        />
      </Card>
    </>
  );
}

export async function openFile(path: string, filename: string): Promise<void> {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(await api<Blob>("GET", path));
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
}

export function Ticket({ id }: { id: string }) {
  const { t, date, num } = useLanguage();
  const path = `/v1/me/tickets/${encodeURIComponent(id)}`;
  const ticket = useApi<Schemas["TicketDetail"]>(path);
  const [file, setFile] = useState<File>();
  return (
    <Show of={ticket}>
      {(data) => (
        <>
          <h1 dir="auto">
            #{data.number} {data.subject}
          </h1>
          <Card
            title={<State of={data.status} />}
            actions={
              data.status !== "closed" && (
                <Action
                  run={async () => {
                    await api("POST", `${path}/close`);
                    await ticket.reload();
                  }}
                >
                  {t("بستن تیکت", "Close ticket")}
                </Action>
              )
            }
          >
            {data.messages.map((message) => (
              <div key={message.id} className={`message ${message.author_kind === "user" ? "" : "staff"}`}>
                <small>
                  {message.author_kind === "user" ? t("شما", "You") : t("پشتیبانی", "Support")} · {date(message.created_at, true)}
                </small>
                <div dir="auto">{message.body}</div>
              </div>
            ))}
            {data.attachments.length > 0 && <h3>{t("فایل‌ها", "Files")}</h3>}
            {data.attachments.map((item) => (
              <Action key={item.id} run={() => openFile(`${path}/attachments/${item.id}`, item.filename)}>
                {item.filename} ({num(Math.ceil(item.size / 1024))} KB)
              </Action>
            ))}
          </Card>
          {data.status !== "closed" && (
            <Card title={t("پاسخ", "Reply")}>
              <Form
                fields={[{ name: "body", label: t("متن", "Message"), type: "textarea", required: true }]}
                button={t("ارسال", "Send")}
                submit={async (values) => {
                  await api("POST", `${path}/messages`, { body: values });
                  await ticket.reload();
                }}
              />
              <div className="form">
                <label>
                  {t("پیوست فایل", "Attach a file")}
                  <input type="file" accept="image/png,image/jpeg,image/webp,application/pdf,text/plain" onChange={(event) => setFile(event.target.files?.[0])} />
                </label>
                {file && (
                  <Action
                    run={async () => {
                      const form = new FormData();
                      form.set("file", file);
                      await api("POST", `${path}/attachments`, { form });
                      setFile(undefined);
                      await ticket.reload();
                    }}
                  >
                    {t("بارگذاری", "Upload")}
                  </Action>
                )}
              </div>
            </Card>
          )}
        </>
      )}
    </Show>
  );
}

export function Account() {
  const { t, date, lang } = useLanguage();
  const me = useApi<Schemas["Me"]>("/v1/me");
  const sessions = useApi<Schemas["SessionOut"][]>("/v1/me/sessions");
  const consents = useApi<Record<string, boolean>>("/v1/me/consents");
  const apps = useApi<{ client_id: string; name: string; scopes: string[]; authorized_at: string }[]>("/v1/me/applications");
  const events = usePages<Schemas["SecurityEventOut"]>("/v1/me/security-events");
  return (
    <>
      <h1>{t("حساب من", "My account")}</h1>
      <Show of={me}>
        {(data) => (
          <Card title={data.email ?? data.display_name}>
            <Form
              keep
              fields={[
                { name: "display_name", label: t("نام", "Name"), value: data.display_name },
                { name: "locale", label: t("زبان پیام‌ها", "Language of messages"), value: data.locale, options: [["fa", "فارسی"], ["en", "English"]] },
              ]}
              button={t("ذخیره", "Save")}
              submit={(values) => api("PATCH", "/v1/me", { body: { ...values, display_name: values.display_name ?? "" } })}
            />
            <p>
              <a href={`${PLATFORM}/account?lang=${lang}`}>{t("اتصال تلگرام، دریافت داده‌ها و حذف حساب", "Link Telegram, download your data, delete the account")}</a>
            </p>
          </Card>
        )}
      </Show>
      <Card title={t("دستگاه‌ها", "Devices")}>
        <Show of={sessions}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.id}
              columns={[
                { head: t("دستگاه", "Device"), cell: (row) => <span dir="ltr">{row.user_agent}</span> },
                { head: t("آخرین استفاده", "Last seen"), cell: (row) => date(row.last_seen_at, true) },
                {
                  head: "",
                  cell: (row) =>
                    row.current ? t("همین دستگاه", "This device") : (
                      <Action
                        run={async () => {
                          await api("DELETE", `/v1/me/sessions/${row.id}`);
                          await sessions.reload();
                        }}
                      >
                        {t("خروج", "Sign out")}
                      </Action>
                    ),
                },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("رضایت‌ها", "Consents")}>
        <Show of={consents}>
          {(data) => (
            <Table
              rows={Object.entries(data)}
              id={([purpose]) => purpose}
              columns={[
                { head: t("موضوع", "Purpose"), cell: ([purpose]) => ({ analytics: t("آمار استفاده‌ی ناشناس", "Pseudonymous usage statistics"), marketing: t("خبر و پیشنهاد", "News and offers") })[purpose] ?? purpose },
                {
                  head: t("وضعیت", "State"),
                  cell: ([purpose, granted]) => (
                    <Action
                      run={async () => {
                        await api("PUT", `/v1/me/consents/${purpose}`, { body: { granted: !granted } });
                        await consents.reload();
                      }}
                    >
                      {granted ? t("داده شده؛ پس گرفتن", "Given; withdraw") : t("داده نشده؛ اجازه دادن", "Not given; allow")}
                    </Action>
                  ),
                },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card title={t("برنامه‌های متصل", "Connected applications")}>
        <Show of={apps}>
          {(rows) => (
            <Table
              rows={rows}
              id={(row) => row.client_id}
              columns={[
                { head: t("برنامه", "Application"), cell: (row) => row.name },
                { head: t("دسترسی", "Access"), cell: (row) => <code dir="ltr">{row.scopes.join(" ")}</code> },
                { head: t("از", "Since"), cell: (row) => date(row.authorized_at) },
                {
                  head: "",
                  cell: (row) => (
                    <Action
                      run={async () => {
                        await api("DELETE", `/v1/me/applications/${row.client_id}`);
                        await apps.reload();
                      }}
                    >
                      {t("قطع دسترسی", "Remove access")}
                    </Action>
                  ),
                },
              ]}
            />
          )}
        </Show>
      </Card>
      <Card>
        <Fold title={t("رویدادهای امنیتی", "Security events")}>
          <Show of={events}>
            {(rows) => (
              <Table
                rows={rows}
                more={events.loadMore}
                id={(row) => row.id}
                columns={[
                  { head: t("رویداد", "Event"), cell: (row) => row.kind },
                  { head: t("زمان", "Time"), cell: (row) => date(row.created_at, true) },
                  { head: t("شبکه", "Network"), cell: (row) => <span dir="ltr">{row.ip_prefix}</span> },
                ]}
              />
            )}
          </Show>
        </Fold>
      </Card>
    </>
  );
}
