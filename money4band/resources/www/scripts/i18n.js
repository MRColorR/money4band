"use strict";

// Dashboard internationalisation (vanilla, no dependencies).
//
// Locale files in /locales/*.js register their strings on
// window.m4bLocales and are loaded (deferred, in order) before this
// script, so translations are available synchronously to every other
// dashboard script. All seven locales are small and served locally;
// loading them up front avoids an async race with the first render
// and guarantees the English fallback is always present.
//
// Language choice: a saved choice wins, otherwise the first supported
// entry of navigator.languages, otherwise English. Missing keys fall
// back to English, then to the key itself.
(() => {
  const supported = ["en", "it", "es", "pt-BR", "fr", "de", "zh-Hans"];
  const storageKey = "money4band.dashboard.language";

  function normalize(tag) {
    if (!tag) return undefined;
    const lower = String(tag).toLowerCase();
    const exact = supported.find((code) => code.toLowerCase() === lower);
    if (exact) return exact;
    const primary = lower.split("-")[0];
    // Only Simplified Chinese and Brazilian Portuguese are shipped;
    // map any zh-*/pt-* preference onto them rather than English.
    if (primary === "zh") return "zh-Hans";
    if (primary === "pt") return "pt-BR";
    return supported.find((code) => code === primary);
  }

  function detect() {
    try {
      const saved = normalize(localStorage.getItem(storageKey));
      if (saved) return saved;
    } catch {
      // Storage unavailable: fall through to device languages.
    }
    const preferences = navigator.languages?.length
      ? navigator.languages
      : [navigator.language];
    for (const preference of preferences) {
      const match = normalize(preference);
      if (match) return match;
    }
    return "en";
  }

  let language = detect();

  function t(key, params) {
    const locales = window.m4bLocales || {};
    const template = locales[language]?.[key] ?? locales.en?.[key] ?? key;
    if (!params) return template;
    return template.replace(/\{(\w+)\}/g, (match, name) =>
      params[name] === undefined ? match : String(params[name]));
  }

  // API detail strings are intentionally stable and remain English for API clients.
  // Localise only exact known messages; never interpret server data as markup.
  function apiDetail(detail) {
    if (typeof detail !== "string") return t("common.requestFailed");
    const messages = new Map([
      ["Stop the M4B stack before continuing.", "api.stopStack"],
      ["Remove the existing stack containers before restoring.", "api.removeContainers"],
      ["Restore requires a fresh installation without saved state.", "api.freshInstallation"],
      ["Run setup before creating an archive.", "api.runSetup"],
      ["An archive volume conflicts with Docker state on this machine.", "api.volumeConflict"],
      ["The portable archive is empty.", "api.archiveEmpty"],
      ["Invalid setup request.", "api.invalidSetup"],
      ["Invalid import request.", "api.invalidImport"],
      ["No update available", "api.noUpdate"],
      ["Check that Docker and local storage are available.", "api.checkStorage"],
    ]);
    const key = messages.get(detail);
    return key ? t(key) : detail;
  }

  function apply() {
    document.documentElement.lang = language;
    for (const node of document.querySelectorAll("[data-i18n]")) {
      node.textContent = t(node.dataset.i18n);
    }
    // Only for strings that contain markup from our own locale files
    // (for example <strong> or <code>); never for server data.
    for (const node of document.querySelectorAll("[data-i18n-html]")) {
      node.innerHTML = t(node.dataset.i18nHtml);
    }
    for (const node of document.querySelectorAll("[data-i18n-aria-label]")) {
      node.setAttribute("aria-label", t(node.dataset.i18nAriaLabel));
    }
    for (const node of document.querySelectorAll("[data-i18n-placeholder]")) {
      node.placeholder = t(node.dataset.i18nPlaceholder);
    }
    const select = document.querySelector("#language-select");
    if (select) select.value = language;
  }

  function setLanguage(next) {
    const normalized = normalize(next);
    if (!normalized || normalized === language) {
      apply();
      return;
    }
    language = normalized;
    try {
      localStorage.setItem(storageKey, language);
    } catch {
      // The choice still applies to the current page.
    }
    apply();
    // Dynamic surfaces (status, catalog, setup lists) re-render from
    // their last known data when they hear this event.
    document.dispatchEvent(new CustomEvent("m4b:languagechange", {
      detail: { language },
    }));
  }

  window.m4bI18n = {
    t,
    apiDetail,
    setLanguage,
    supported: [...supported],
    get language() { return language; },
  };

  // Deferred scripts run after the document is parsed, so the static
  // markup can be translated before the other dashboard scripts run.
  apply();
  document.querySelector("#language-select")
    ?.addEventListener("change", (event) => setLanguage(event.target.value));
})();
