// List page components, registered with Alpine.js (CSP build: no inline expressions).
document.addEventListener("alpine:init", () => {
  window.Alpine.data("copyLink", () => ({
    copied: false,
    init() {
      this.labels = { copy: this.$el.dataset.copy, copied: this.$el.dataset.copied };
    },
    copy() {
      const input = this.$refs.url;
      input.select();
      navigator.clipboard.writeText(input.value).then(() => {
        this.copied = true;
        setTimeout(() => (this.copied = false), 2000);
      });
    },
    label() {
      return this.copied ? this.labels.copied : this.labels.copy;
    },
  }));
});
