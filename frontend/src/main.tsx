import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "./index.css";
import { onSessionChange } from "./api/client";
import { afterSessionEnded } from "./returnPath";
import { queryClient, router } from "./router";

// Session over (logout, or a refresh that failed): forget cached data, show the login page,
// which returns here after sign-in (Demo 4 finding 1). The OAuth consent page stays put: it
// shows its own sign-in form and must keep its one-time `?request=`.
onSessionChange((signedIn) => {
  if (!signedIn) {
    queryClient.clear();
    const search = afterSessionEnded(window.location.pathname + window.location.search);
    if (search !== null) void router.navigate({ to: "/login", search });
  }
});

const el = document.getElementById("root");
if (!el) throw new Error("#root is missing from index.html");
createRoot(el).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
