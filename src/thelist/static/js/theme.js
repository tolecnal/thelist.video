// Theme toggle, registered as an Alpine.js component (CSP build: no inline expressions).
document.addEventListener("alpine:init", () => {
  window.Alpine.data("themeToggle", () => ({
    dark: document.documentElement.dataset.theme === "dark",
    toggle() {
      this.dark = !this.dark;
      const theme = this.dark ? "dark" : "light";
      document.documentElement.dataset.theme = theme;
      localStorage.setItem("theme", theme);
    },
    label() {
      return this.dark ? "Switch to light theme" : "Switch to dark theme";
    },
  }));
});
