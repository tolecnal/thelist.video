// Theme toggle (icons follow data-theme through CSS, so they are right before Alpine loads),
// registered as an Alpine.js component (CSP build: no inline expressions).
// Follows the OS prefers-color-scheme live unless the user explicitly chose "light" or "dark"
// (Django Admin also shares localStorage.theme and writes "auto" for system mode).
document.addEventListener("alpine:init", () => {
  const media = window.matchMedia("(prefers-color-scheme: dark)");

  function storedTheme() {
    try {
      const value = localStorage.getItem("theme");
      return value === "light" || value === "dark" ? value : null;
    } catch (e) {
      return null;
    }
  }

  window.Alpine.data("themeToggle", () => ({
    dark: document.documentElement.dataset.theme === "dark",
    init() {
      media.addEventListener("change", (event) => {
        if (storedTheme() !== null) return;
        this.dark = event.matches;
        document.documentElement.dataset.theme = this.dark ? "dark" : "light";
      });
    },
    toggle() {
      this.dark = !this.dark;
      const theme = this.dark ? "dark" : "light";
      document.documentElement.dataset.theme = theme;
      try {
        localStorage.setItem("theme", theme);
      } catch (e) {
        // Storage blocked: the choice lasts for this page only.
      }
    },
    label() {
      return this.dark ? "Switch to light theme" : "Switch to dark theme";
    },
  }));
});
