// Only one tab of the app per browser. A second tab is blocked; "Use here" moves the app to it.
(() => {
  if (!("BroadcastChannel" in window)) return;
  const FORCE_KEY = "kryllix-tab-take-over";
  const channel = new BroadcastChannel("kryllix-trade-tab");
  const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  const realFetch = window.fetch.bind(window);
  const never = () => new Promise(() => {});
  let status = "pending";
  let allow;
  const allowed = new Promise((resolve) => { allow = resolve; });

  // Requests wait until this tab owns the app; a blocked tab never sends any, so it
  // does not poll, alert or change anything.
  window.fetch = (...args) => {
    if (status === "blocked") return never();
    return allowed.then(() => (status === "blocked" ? never() : realFetch(...args)));
  };

  function showBlocker() {
    const dialog = document.createElement("dialog");
    dialog.className = "tab-blocker";
    const title = document.createElement("strong");
    title.textContent = "Kryllix Trade is already open in another tab";
    const detail = document.createElement("p");
    detail.textContent = "Only one tab is allowed. Close this tab, or use the app here instead.";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "primary-button";
    button.textContent = "Use here";
    button.addEventListener("click", () => {
      try { window.sessionStorage.setItem(FORCE_KEY, "1"); } catch { /* ignore */ }
      window.location.reload();
    });
    dialog.append(title, detail, button);
    // Escape must not close it and give the page back.
    dialog.addEventListener("cancel", (event) => event.preventDefault());
    dialog.addEventListener("close", () => dialog.showModal());
    document.body.append(dialog);
    dialog.showModal();
  }

  function block() {
    if (status === "blocked") return;
    status = "blocked";
    allow();
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", showBlocker);
    else showBlocker();
  }

  function claim() {
    if (status !== "pending") return;
    status = "owner";
    channel.postMessage({ type: "claim", id });
    allow();
  }

  channel.addEventListener("message", ({ data }) => {
    if (!data || data.id === id) return;
    if (data.type === "claim") block();
    else if (data.type === "here") { if (status === "pending") block(); }
    else if (data.type === "who" || data.type === "pending") {
      if (status === "owner") channel.postMessage({ type: "here", id });
      else if (status === "pending") {
        // Two tabs opened together (a restored browser session): the older one wins.
        if (data.id < id) block();
        else if (data.type === "who") channel.postMessage({ type: "pending", id });
      }
    }
  });

  // A page brought back by the Back button must ask again.
  window.addEventListener("pageshow", (event) => { if (event.persisted) window.location.reload(); });

  let takeOver = false;
  try {
    takeOver = window.sessionStorage.getItem(FORCE_KEY) === "1";
    window.sessionStorage.removeItem(FORCE_KEY);
  } catch { /* ignore */ }
  if (takeOver) claim();
  else {
    channel.postMessage({ type: "who", id });
    window.setTimeout(claim, 400);
  }
})();
