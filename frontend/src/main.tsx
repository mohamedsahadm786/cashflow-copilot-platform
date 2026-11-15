import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import "./index.css";
import { onSessionChange } from "./api/client";
import { queryClient, router } from "./router";

// Session over (logout, or a refresh that failed): forget cached data, show the login page.
onSessionChange((signedIn) => {
  if (!signedIn) {
    queryClient.clear();
    void router.navigate({ to: "/login" });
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
