"use strict";

(() => {
  const key = "money4band.dashboard.theme";
  const page = document.documentElement;
  try {
    if (localStorage.getItem(key) === "light") page.dataset.theme = "light";
  } catch {
    // Dark remains the default when browser storage is unavailable.
  }

  document.addEventListener("DOMContentLoaded", () => {
    const toggle = document.querySelector("#theme-toggle");
    toggle.checked = page.dataset.theme === "dark";
    toggle.addEventListener("change", () => {
      page.dataset.theme = toggle.checked ? "dark" : "light";
      try {
        localStorage.setItem(key, page.dataset.theme);
      } catch {
        // The switch still applies to the current page.
      }
    });
  });
})();
