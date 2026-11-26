(() => {
  const STORAGE_KEY = "kryllix-theme";
  const root = document.documentElement;
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const THEME_COLORS = { light: "#1b1a19", dark: "#11100f" };

  function storedMode() {
    try {
      const mode = window.localStorage.getItem(STORAGE_KEY);
      return mode === "light" || mode === "dark" ? mode : "system";
    } catch {
      return "system";
    }
  }

  function apply(mode) {
    const theme = mode === "system" ? (media.matches ? "dark" : "light") : mode;
    root.dataset.theme = theme;
    root.dataset.themeMode = mode;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", THEME_COLORS[theme]);
    document.querySelectorAll("[data-theme-mode]").forEach((button) => {
      const active = button.dataset.themeMode === mode;
      button.classList.toggle("active", active);
      button.setAttribute("aria-checked", String(active));
    });
  }

  function setMode(mode) {
    try {
      if (mode === "system") window.localStorage.removeItem(STORAGE_KEY);
      else window.localStorage.setItem(STORAGE_KEY, mode);
    } catch {
      // Storage can be unavailable; the choice then lasts for this page only.
    }
    apply(mode);
  }

  apply(storedMode());
  media.addEventListener("change", () => {
    if (storedMode() === "system") apply("system");
  });
  document.addEventListener("DOMContentLoaded", () => {
    apply(storedMode());
    document.querySelectorAll("[data-theme-mode]").forEach((button) => {
      button.addEventListener("click", () => setMode(button.dataset.themeMode));
    });
  });
})();
