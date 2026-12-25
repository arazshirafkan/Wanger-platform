import { createContext, type ReactNode, useContext, useEffect, useMemo, useState } from "react";

export type Lang = "fa" | "en";
interface Language {
  lang: Lang;
  setLang: (lang: Lang) => void;
  /** Both texts stand where they are used, so a missing translation cannot compile. */
  t: (fa: string, en: string) => string;
  num: (value: number) => string;
  date: (value: string | null | undefined, withTime?: boolean) => string;
  name: (item: { name_fa: string; name_en: string }) => string;
}

const Context = createContext<Language | null>(null);

export function makeLanguage(lang: Lang, setLang: (lang: Lang) => void): Language {
  const locale = lang === "fa" ? "fa-IR" : "en-GB";
  return {
    lang,
    setLang,
    t: (fa, en) => (lang === "fa" ? fa : en),
    num: (value) => value.toLocaleString(locale),
    date: (value, withTime = false) =>
      value ? new Date(value).toLocaleString(locale, { dateStyle: "medium", ...(withTime && { timeStyle: "short" }) }) : "—",
    name: (item) => (lang === "fa" ? item.name_fa : item.name_en),
  };
}

export function LanguageProvider({ children }: { children: ReactNode }) {
  const [lang, setLang] = useState<Lang>(() => (localStorage.getItem("lang") === "en" ? "en" : "fa"));
  useEffect(() => {
    localStorage.setItem("lang", lang);
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "fa" ? "rtl" : "ltr";
  }, [lang]);
  const value = useMemo(() => makeLanguage(lang, setLang), [lang]);
  return <Context value={value}>{children}</Context>;
}

export function useLanguage(): Language {
  const value = useContext(Context);
  if (!value) throw new Error("LanguageProvider is missing");
  return value;
}

const ERRORS: Record<string, [string, string]> = {
  application_suspended: ["این برنامه تعلیق شده است.", "This application is suspended."],
  bad_gateway: ["سرویس در حال بیدار شدن است؛ کمی بعد دوباره تلاش کنید.", "The service is waking up; try again shortly."],
  email_not_verified: ["اول ایمیل خود را تأیید کنید.", "Verify your e-mail address first."],
  file_size: ["حجم فایل مجاز نیست.", "The file size is not allowed."],
  idempotency_key_reused: ["این درخواست قبلاً ثبت شده است.", "This request was already recorded."],
  invalid_request: ["بعضی مقدارها درست نیستند.", "Some values are not valid."],
  last_login_method: ["پیش از حذف ورود با گوگل، رمز عبور بگذارید.", "Set a password before removing Google sign-in."],
  last_owner: ["آخرین مالک را نمی‌توان حذف کرد.", "The last owner cannot be removed."],
  missing_role: ["نقش شما اجازه‌ی این کار را ندارد.", "Your role does not allow this."],
  not_found: ["پیدا نشد.", "Not found."],
  promotion_already_used: ["این کد را قبلاً استفاده کرده‌اید.", "You have already used this code."],
  promotion_not_valid: ["این کد معتبر نیست.", "This code is not valid."],
  rate_limited: ["تعداد درخواست‌ها زیاد است؛ کمی صبر کنید.", "Too many requests; wait a moment."],
  reauthentication_required: ["برای این کار باید دوباره وارد شوید.", "Sign in again to do this."],
  stronger_login_required: ["برای بخش مدیریت با گوگل وارد شوید.", "Sign in with Google to use the administration area."],
  ticket_closed: ["این تیکت بسته شده است.", "This ticket is closed."],
  too_many_tickets: ["تیکت‌های باز شما زیاد است.", "You have too many open tickets."],
  validation_error: ["این مقدارها درست نیستند", "These values are not valid"],
  unsupported_file: ["این نوع فایل پذیرفته نمی‌شود.", "This type of file is not accepted."],
};

export function explain(error: unknown, t: Language["t"]): string {
  if (error instanceof Error && "code" in error) {
    const { code, message, requestId, details } = error as Error & { code: string; requestId: string; details?: { errors?: { loc: string[] }[] } };
    const known = ERRORS[code];
    const fields = details?.errors?.map((item) => item.loc.filter((part) => part !== "body").join(".")).join("، ");
    let text = known ? t(...known) : t(`انجام نشد (${code}).`, message);
    if (fields) text += `: ${fields}`;
    return requestId ? `${text} [${requestId.slice(-8)}]` : text;
  }
  return t("ارتباط با سرویس برقرار نشد.", "The service could not be reached.");
}
