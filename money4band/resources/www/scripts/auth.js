"use strict";

(() => {
  const button = document.querySelector("#sign-out");
  const dialog = document.querySelector("#login-dialog");
  const form = document.querySelector("#login-form");
  const input = document.querySelector("#api-key");
  const errorOutput = document.querySelector("#sign-in-error");
  let signIn;

  function setSessionMarker(active) {
    document.cookie = active
      ? "m4b_logged_in=1;path=/;samesite=strict"
      : "m4b_logged_in=;path=/;max-age=0";
    button.hidden = !active;
  }

  async function signInWithToken(token) {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    if (!response.ok) return false;
    setSessionMarker(true);
    return true;
  }

  function askToSignIn() {
    if (signIn) return signIn;
    errorOutput.textContent = "";
    dialog.returnValue = "";
    dialog.showModal();
    signIn = new Promise((resolve) => {
      dialog.addEventListener("close", () => {
        input.value = "";
        signIn = undefined;
        resolve(dialog.returnValue === "signed-in");
      }, { once: true });
    });
    return signIn;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("[type=submit]");
    submit.disabled = true;
    try {
      if (await signInWithToken(input.value.trim())) {
        dialog.close("signed-in");
      } else {
        errorOutput.textContent = "The API key was rejected. Check the key and try again.";
        input.select();
      }
    } catch {
      errorOutput.textContent = "Money4Band could not be reached. Try again.";
    } finally {
      submit.disabled = false;
    }
  });

  document.querySelector("#cancel-sign-in").addEventListener("click", () => dialog.close());
  button.hidden = !document.cookie.split("; ").includes("m4b_logged_in=1");
  button.addEventListener("click", async () => {
    try {
      const response = await fetch("/api/auth/logout", { method: "POST" });
      if (!response.ok) throw new Error();
      setSessionMarker(false);
      window.location.reload();
    } catch {
      const message = document.querySelector("#action-message");
      message.hidden = false;
      message.textContent = "Could not sign out. Try again.";
    }
  });

  const url = new URL(window.location.href);
  const token = url.searchParams.get("token");
  if (token) {
    url.searchParams.delete("token");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
  const startup = token ? signInWithToken(token).catch(() => false) : Promise.resolve();
  window.m4bFetch = async (path, options) => {
    await startup;
    const response = await fetch(path, options);
    if (response.status !== 401) return response;
    const signedIn = await askToSignIn();
    return signedIn ? fetch(path, options) : response;
  };
})();
