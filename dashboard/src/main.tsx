import { createRoot } from "react-dom/client";

import { App } from "./app.tsx";
import { LanguageProvider } from "./lib/i18n.tsx";

createRoot(document.getElementById("root")!).render(
  <LanguageProvider>
    <App />
  </LanguageProvider>,
);
