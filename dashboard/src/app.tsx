import { type ReactNode, useEffect, useState } from "react";

import { Operations, ProductConfig } from "./admin/operations.tsx";
import { DeskTicket, Desk, User, Users } from "./admin/people.tsx";
import { AdminHome, Analytics, Applications, Audit, OneProduct, Plans, Products, StatusDesk } from "./admin/platform.tsx";
import { auth, PLATFORM, useApi } from "./lib/api.ts";
import { useLanguage } from "./lib/i18n.tsx";
import { Link, navigate, usePath } from "./lib/router.tsx";
import { Problem } from "./lib/ui.tsx";
import { Developer } from "./user/developer.tsx";
import { Account, Notifications, Overview, Ticket, Tickets } from "./user/pages.tsx";

type Role = "owner" | "admin" | "support" | "analyst";
interface Route {
  path: string;
  title?: [fa: string, en: string];
  page: (id: string) => ReactNode;
  /** Who sees the link. The API decides on every request; this only keeps dead links out of the menu. */
  roles?: Role[];
}

const ROUTES: Route[] = [
  { path: "/", title: ["پلن و اعتبار", "Plan and credits"], page: () => <Overview /> },
  { path: "/notifications", title: ["اعلان‌ها", "Notifications"], page: () => <Notifications /> },
  { path: "/tickets", title: ["پشتیبانی", "Support"], page: () => <Tickets /> },
  { path: "/tickets/:id", page: (id) => <Ticket id={id} /> },
  { path: "/account", title: ["حساب من", "My account"], page: () => <Account /> },
  { path: "/developer", title: ["توسعه‌دهندگان", "Developers"], page: () => <Developer /> },
  { path: "/admin", title: ["نمای کلی", "Overview"], roles: ["analyst"], page: () => <AdminHome /> },
  { path: "/admin/users", title: ["کاربران", "Users"], roles: ["admin"], page: () => <Users /> },
  { path: "/admin/users/:id", page: (id) => <User id={id} /> },
  { path: "/admin/products", title: ["محصول‌ها", "Products"], roles: ["admin"], page: () => <Products /> },
  { path: "/admin/products/:id", page: (id) => <OneProduct slug={id} /> },
  { path: "/admin/plans", title: ["پلن‌ها", "Plans"], roles: ["admin"], page: () => <Plans /> },
  { path: "/admin/tickets", title: ["میز پشتیبانی", "Support desk"], roles: ["support"], page: () => <Desk /> },
  { path: "/admin/tickets/:id", page: (id) => <DeskTicket id={id} /> },
  { path: "/admin/status", title: ["وضعیت سرویس‌ها", "Service status"], roles: ["admin"], page: () => <StatusDesk /> },
  { path: "/admin/operations", title: ["هشدارها و کارها", "Alerts and jobs"], roles: ["admin"], page: () => <Operations /> },
  { path: "/admin/config", title: ["پرچم‌ها و تنظیمات", "Flags and settings"], roles: ["admin"], page: () => <ProductConfig /> },
  { path: "/admin/analytics", title: ["آمار", "Analytics"], roles: ["analyst"], page: () => <Analytics /> },
  { path: "/admin/applications", title: ["برنامه‌های بیرونی", "Outside applications"], roles: ["admin"], page: () => <Applications /> },
  { path: "/admin/audit", title: ["گزارش کارها", "Audit log"], roles: ["owner"], page: () => <Audit /> },
];

export function match(path: string): { route: Route; id: string } | undefined {
  for (const route of ROUTES) {
    const pattern = new RegExp(`^${route.path.replace(":id", "([^/]+)")}/?$`);
    const found = pattern.exec(path);
    if (found) return { route, id: found[1] ?? "" };
  }
  return undefined;
}

const WAS_HERE = "signed-in";

/** Tokens are kept in memory only, so a reload asks Wanger ID again; with a live session it answers without a question. */
export function App() {
  const { t } = useLanguage();
  const [phase, setPhase] = useState<"starting" | "out" | "in">(auth.signedIn ? "in" : "starting");
  const [error, setError] = useState<unknown>();
  useEffect(() => {
    if (phase !== "starting") return;
    if (location.pathname === "/callback") {
      const search = location.search;
      navigate("/", true); // the code must not stay in the address bar or be used twice
      auth.handleCallback(search).then(
        (to) => {
          localStorage.setItem(WAS_HERE, "1");
          navigate(to, true);
          setPhase("in");
        },
        (failure) => {
          localStorage.removeItem(WAS_HERE);
          setError(failure);
          setPhase("out");
        },
      );
    } else if (localStorage.getItem(WAS_HERE)) {
      localStorage.removeItem(WAS_HERE); // set again on success, so a failure cannot loop
      void auth.login();
    } else {
      setPhase("out");
    }
  }, [phase]);

  if (phase === "in") return <Layout />;
  return (
    <main className="landing card">
      <h1>{t("حساب وانگر", "Wanger account")}</h1>
      {phase === "starting" ? (
        <p role="status">{t("در حال ورود…", "Signing in…")}</p>
      ) : (
        <>
          <p>{t("پلن، اعتبار، اعلان‌ها و پشتیبانی همه‌ی محصول‌های وانگر در یک جا.", "Plan, credits, notifications and support of every Wanger product in one place.")}</p>
          {error ? <p role="alert" className="error">{t("ورود کامل نشد؛ دوباره تلاش کنید.", "Sign-in did not complete; try again.")}</p> : null}
          <button type="button" className="primary" onClick={() => void auth.login(location.pathname)}>
            {t("ورود با حساب وانگر", "Sign in with Wanger ID")}
          </button>
        </>
      )}
      <p>
        <LanguageButton /> <a href={`${PLATFORM}/status`}>{t("وضعیت سرویس‌ها", "Service status")}</a>
      </p>
    </main>
  );
}

function LanguageButton() {
  const { lang, setLang } = useLanguage();
  return (
    <button type="button" lang={lang === "fa" ? "en" : "fa"} onClick={() => setLang(lang === "fa" ? "en" : "fa")}>
      {lang === "fa" ? "English" : "فارسی"}
    </button>
  );
}

function Layout() {
  const { t } = useLanguage();
  const path = usePath();
  const [open, setOpen] = useState(false);
  const staff = useApi<{ roles: { role: Role; product: string | null }[] }>("/v1/admin/me");
  const roles = new Set(staff.data?.roles.map((role) => role.role));
  const unread = useApi<Record<string, number>>("/v1/me/notifications/unread-count");
  const waiting = Object.values(unread.data ?? {}).reduce((a, b) => a + b, 0);
  const found = match(path);
  useEffect(() => setOpen(false), [path]);

  const mine = ROUTES.filter((route) => route.title && !route.roles);
  const theirs = ROUTES.filter((route) => route.roles && (roles.has("owner") || (roles.has("admin") && !route.roles.includes("owner")) || route.roles.some((role) => roles.has(role))));
  const links = (routes: Route[]) =>
    routes.map((route) => (
      <Link key={route.path} to={route.path}>
        {t(...route.title!)}
        {route.path === "/notifications" && waiting > 0 && ` (${waiting.toLocaleString(t("fa-IR", "en-GB"))})`}
      </Link>
    ));

  return (
    <div className="layout">
      <aside className={open ? "side" : "side closed"}>
        <div className="top">
          <Link to="/" className="brand">
            {t("وانگر", "Wanger")}
          </Link>
          <button type="button" className="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
            {t("فهرست", "Menu")}
          </button>
        </div>
        <div className="links">
          <nav aria-label={t("حساب", "Account")}>{links(mine)}</nav>
          {theirs.length > 0 && (
            <>
              <h2>{t("مدیریت", "Administration")}</h2>
              <nav aria-label={t("مدیریت", "Administration")}>{links(theirs)}</nav>
            </>
          )}
          <div className="foot">
            <LanguageButton />
            <button
              type="button"
              onClick={() => {
                localStorage.removeItem(WAS_HERE);
                location.assign(auth.logoutUrl(`${location.origin}/`));
              }}
            >
              {t("خروج", "Sign out")}
            </button>
          </div>
        </div>
      </aside>
      <main className="content" key={path}>
        {found ? found.route.page(found.id) : <Problem error={Object.assign(new Error("Not found"), { code: "not_found", requestId: "" })} />}
      </main>
    </div>
  );
}
