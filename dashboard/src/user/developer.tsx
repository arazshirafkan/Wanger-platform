import { WangerError } from "@sdk/http.ts";
import { useState } from "react";

import { api, PLATFORM, type Schemas, useApi } from "../lib/api.ts";
import { useLanguage } from "../lib/i18n.tsx";
import { Action, Card, Fold, Form, Secret, Show, State, Table } from "../lib/ui.tsx";

type Application = Schemas["ApplicationOut"];
interface Platform {
  scopes: string[];
  sdks: { language: string; version: string; status: string; released_on: string; notes: string }[];
  terms_version: string;
}

export function Developer() {
  const { t } = useLanguage();
  const account = useApi<Schemas["AccountOut"]>("/v1/developer/account");
  const missing = account.error instanceof WangerError && account.error.status === 404;
  return (
    <>
      <h1>{t("توسعه‌دهندگان", "Developers")}</h1>
      <p>
        <a href={`${PLATFORM}/docs`}>{t("مستندات API", "API documentation")}</a>
      </p>
      {missing ? (
        <Card title={t("ساخت حساب توسعه‌دهنده", "Create a developer account")}>
          <Form
            fields={[
              { name: "name", label: t("نام شما یا گروه", "Your or your team's name"), required: true },
              { name: "website", label: t("وب‌سایت", "Website"), type: "url" },
              { name: "accept_terms", label: t("شرایط استفاده از API را می‌پذیرم", "I accept the API terms of use"), type: "checkbox", required: true },
            ]}
            button={t("ساخت حساب", "Create account")}
            submit={async (values) => {
              await api("POST", "/v1/developer/account", { body: values });
              await account.reload();
            }}
          />
        </Card>
      ) : (
        <Show of={account}>{() => <Applications />}</Show>
      )}
    </>
  );
}

function Applications() {
  const { t } = useLanguage();
  const apps = useApi<Application[]>("/v1/developer/applications");
  const platform = useApi<Platform>("/v1/developer/platform");
  const [secret, setSecret] = useState<string>();
  return (
    <>
      {secret && <Secret label={t("رمز برنامه (client secret)", "Client secret")} value={secret} />}
      <Show of={apps}>
        {(rows) => rows.map((app) => <OneApplication key={app.id} app={app} scopes={platform.data?.scopes ?? []} reload={apps.reload} />)}
      </Show>
      <Card title={t("برنامه‌ی جدید", "New application")}>
        <Form
          fields={[
            { name: "name", label: t("نام", "Name"), required: true },
            { name: "description", label: t("چه کار می‌کند؟", "What does it do?"), type: "textarea", required: true },
            { name: "kind", label: t("نوع", "Kind"), options: [["public", t("مرورگر یا موبایل", "Browser or mobile")], ["confidential", t("سرور", "Server")]] },
            { name: "redirect_uris", label: t("آدرس‌های بازگشت (هر خط یکی)", "Redirect addresses (one per line)"), type: "lines", required: true },
            { name: "homepage_url", label: t("صفحه‌ی اصلی", "Home page"), type: "url" },
            { name: "privacy_url", label: t("سیاست حریم خصوصی", "Privacy policy"), type: "url" },
          ]}
          button={t("ساخت", "Create")}
          submit={async (values) => {
            const made = await api<Schemas["NewApplication"]>("POST", "/v1/developer/applications", { body: values });
            setSecret(made.client_secret ?? undefined);
            await apps.reload();
          }}
        />
      </Card>
      {!!platform.data?.sdks.length && (
        <Card title="SDK">
          <Table
            rows={platform.data.sdks}
            id={(row) => row.language + row.version}
            columns={[
              { head: t("زبان", "Language"), cell: (row) => row.language },
              { head: t("نسخه", "Version"), cell: (row) => row.version },
              { head: t("وضعیت", "Status"), cell: (row) => row.status },
            ]}
          />
        </Card>
      )}
    </>
  );
}

function OneApplication({ app, scopes, reload }: { app: Application; scopes: string[]; reload: () => Promise<void> }) {
  const { t, date } = useLanguage();
  const path = `/v1/developer/applications/${app.id}`;
  const keys = useApi<Schemas["KeyOut"][]>(`${path}/keys`);
  const [secret, setSecret] = useState<string>();
  const run = (method: string, suffix = "") => async () => {
    await api(method, path + suffix);
    await reload();
  };
  return (
    <Card
      title={app.name}
      actions={
        <>
          <State of={app.status} />
          {app.status === "sandbox" && <Action run={run("POST", "/submit")}>{t("درخواست بررسی", "Submit for review")}</Action>}
          <Action kind="danger" run={run("DELETE")} confirm={t(`«${app.name}» حذف شود؟`, `Delete "${app.name}"?`)}>
            {t("حذف", "Delete")}
          </Action>
        </>
      }
    >
      <p>
        client_id: <code dir="ltr">{app.client_id}</code>
      </p>
      {app.review_note && <p className="message">{app.review_note}</p>}
      <h3>{t("کلیدهای API", "API keys")}</h3>
      {secret && <Secret label={t("کلید", "Key")} value={secret} />}
      <Show of={keys}>
        {(rows) => (
          <Table
            rows={rows}
            id={(row) => row.id}
            columns={[
              { head: t("نام", "Name"), cell: (row) => row.name },
              { head: t("کلید", "Key"), cell: (row) => <code dir="ltr">{row.prefix}…</code> },
              { head: t("محیط", "Environment"), cell: (row) => <State of={row.revoked_at ? "revoked" : row.environment} /> },
              { head: t("آخرین استفاده", "Last used"), cell: (row) => date(row.last_used_at) },
              {
                head: "",
                cell: (row) =>
                  !row.revoked_at && (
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
            ...scopes.map((scope) => ({ name: scope, label: scope, type: "checkbox" as const })),
          ]}
          button={t("ساخت کلید", "Create key")}
          submit={async (values) => {
            const made = await api<{ key: string }>("POST", `${path}/keys`, { body: { name: values.name, scopes: scopes.filter((scope) => values[scope]) } });
            setSecret(made.key);
            await keys.reload();
          }}
        />
      </Fold>
    </Card>
  );
}
