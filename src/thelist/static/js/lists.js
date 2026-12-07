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

  // Drag-to-reorder for the list editor. Move up/down buttons do the same without a mouse.
  window.Alpine.data("sortableList", () => ({
    init() {
      const el = this.$el;
      window.Sortable.create(el, {
        handle: ".drag-handle",
        animation: 150,
        onEnd: (event) => {
          if (event.oldIndex === event.newIndex) return;
          const ids = Array.from(el.querySelectorAll(":scope > li[data-item]")).map(
            (li) => li.dataset.item,
          );
          const token = document.querySelector('meta[name="csrf-token"]').content;
          window.htmx.ajax("POST", el.dataset.url, {
            values: { item: ids },
            target: "#list-items",
            swap: "outerHTML",
            headers: { "X-CSRFToken": token },
          });
        },
      });
    },
  }));

  // Poster picker: a native <dialog>; htmx loads the grid into it.
  window.Alpine.data("posterPicker", () => ({
    init() {
      // However the dialog closes (button, Esc, choosing a poster), empty the grid:
      // htmx stops polling for posters once its element has left the page.
      this.$refs.dialog.addEventListener("close", () => this.$refs.grid.replaceChildren());
      // After a poster is chosen the whole item is swapped in again: give focus back
      // to its "Poster" button instead of losing it to the top of the page.
      if (this.$el.hasAttribute("data-focus-opener")) this.focusOpener();
    },
    focusOpener() {
      this.$refs.opener.focus();
    },
    open() {
      this.$refs.dialog.showModal();
    },
    close() {
      this.$refs.dialog.close();
    },
  }));
});

// Add-to-list menus (<details data-menu>): Esc or a click elsewhere closes an open one.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const open = document.activeElement?.closest("details[data-menu][open]")
    || document.querySelector("details[data-menu][open]");
  if (!open) return;
  open.open = false;
  open.querySelector("summary")?.focus();
});
document.addEventListener("click", (event) => {
  for (const menu of document.querySelectorAll("details[data-menu][open]")) {
    if (!menu.contains(event.target)) menu.open = false;
  }
});

// Add-to-list menus: when a menu's lists arrive, focus moves into them; when "Add" replaces
// its row, focus stays on that row instead of falling back to the page.
document.addEventListener("htmx:load", (event) => {
  const el = event.detail.elt;
  if (!(el instanceof HTMLElement)) return;
  if (el.matches("[data-add-menu]")) {
    (el.querySelector("button") || el).focus();
  } else if (el.matches("[data-add-row]")
    && (document.activeElement === document.body || !document.activeElement)) {
    (el.querySelector("button") || el).focus();
  }
});
