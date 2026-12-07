// Theme toggle (icons follow data-theme through CSS, so they are right before Alpine loads), registered as an Alpine.js component (CSP build: no inline expressions).
document.addEventListener("alpine:init", () => {
  window.Alpine.data("themeToggle", () => ({
    dark: document.documentElement.dataset.theme === "dark",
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
