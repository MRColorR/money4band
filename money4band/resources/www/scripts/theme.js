"use strict";

// Theme preference: "system" (default, follows prefers-color-scheme),
// "light" or "dark" override, persisted in localStorage. The inline
// anti-flash script in index.html applies a saved override before paint;
// this script only wires the selector.
(() => {
  const key = "money4band.dashboard.theme";
  const page = document.documentElement;

  const stored = () => {
    try {
      const value = localStorage.getItem(key);
      return value === "light" || value === "dark" ? value : "system";
    } catch {
      return "system";
    }
  };

  const apply = (preference) => {
    if (preference === "light" || preference === "dark") {
      page.dataset.theme = preference;
    } else {
      delete page.dataset.theme;
    }
  };

  apply(stored());

  document.addEventListener("DOMContentLoaded", () => {
    const select = document.querySelector("#theme-select");
    if (!select) return;
    select.value = stored();
    select.addEventListener("change", () => {
      apply(select.value);
      try {
        if (select.value === "system") {
          localStorage.removeItem(key);
        } else {
          localStorage.setItem(key, select.value);
        }
      } catch {
        // The choice still applies to the current page.
      }
    });
  });
})();
