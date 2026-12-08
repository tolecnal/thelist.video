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
      if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard
          .writeText(input.value)
          .then(() => {
            this.copied = true;
            setTimeout(() => (this.copied = false), 2000);
          })
          .catch(() => {});
      }
    },
    label() {
      return this.copied ? this.labels.copied : this.labels.copy;
    },
  }));

  // Dynamic share modal: presets + custom CxR grid (1x1..6x6), drag-and-drop poster order
  // customization inside the grid, live cache-busted preview, copy link, JPEG download, socials.
  window.Alpine.data("shareModal", () => ({
    grid: "fan",
    ratio: "landscape",
    showRanks: false,
    showTitle: true,
    copied: false,
    loaded: false,
    baseUrl: "",
    cardUrl: "",
    title: "",
    version: "",
    revision: 0,
    defaultOrder: [],
    order: [],
    draggedId: null,
    labels: { copy: "Copy link", copied: "Copied" },
    init() {
      this.baseUrl = this.$el.dataset.baseUrl || "";
      this.cardUrl = this.$el.dataset.cardUrl || "";
      this.title = this.$el.dataset.title || "";
      this.grid = this.$el.dataset.grid || "fan";
      this.ratio = this.$el.dataset.ratio || "landscape";
      this.showRanks = this.$el.dataset.ranks === "1";
      this.showTitle = this.$el.dataset.showTitle !== "0";
      this.version = this.$el.dataset.version || "";
      this.defaultOrder = (this.$el.dataset.defaultOrder || "")
        .split(",")
        .filter(Boolean);
      this.order = this.readTrayOrder();
      this.labels = {
        copy: this.$el.dataset.copy || "Copy link",
        copied: this.$el.dataset.copied || "Copied",
      };
      this.syncInputsFromGrid();
      this.syncButtons();
      this.syncTrayHighlights();
      if (this.$refs.nativeShare && typeof navigator !== "undefined" && navigator.share) {
        this.$refs.nativeShare.classList.remove("hidden");
        this.$refs.nativeShare.classList.add("inline-flex");
      }
      // If the owner drag-reorders the main list on the page, sync default order & bust cache.
      document.addEventListener("htmx:afterSwap", (event) => {
        const listEl = document.getElementById("list-items");
        if (!listEl || event.detail?.elt?.id !== "list-items") return;
        this.revision += 1;
        const wasDefault = this.customItemsParam() === "";
        const liveIds = Array.from(listEl.querySelectorAll("[data-tmdb-id]"))
          .map((el) => el.dataset.tmdbId)
          .filter(Boolean);
        if (liveIds.length) {
          this.defaultOrder = liveIds.slice(0, 60);
          if (wasDefault) this.resetOrder();
        }
      });
    },
    slotCount() {
      if (this.grid === "fan") return 4;
      const parts = this.grid.split("x");
      if (parts.length !== 2) return 4;
      const c = parseInt(parts[0], 10);
      const r = parseInt(parts[1], 10);
      return Number.isFinite(c) && Number.isFinite(r) ? c * r : 4;
    },
    slotsLabel() {
      const n = this.slotCount();
      return `${this.grid === "fan" ? "Classic fan" : this.grid} (${n} ${n === 1 ? "slot" : "slots"})`;
    },
    readTrayOrder() {
      if (!this.$refs.tray) return [...this.defaultOrder];
      return Array.from(this.$refs.tray.querySelectorAll(":scope > li[data-grid-item]")).map(
        (li) => li.dataset.gridItem,
      );
    },
    customItemsParam() {
      if (!this.order.length) return "";
      const limit = Math.min(this.slotCount(), this.order.length);
      const active = this.order.slice(0, limit);
      const def = this.defaultOrder.slice(0, limit);
      if (active.length === def.length && active.every((id, i) => id === def[i])) {
        return "";
      }
      return active.join(",");
    },
    open() {
      this.loaded = true;
      this.syncButtons();
      this.syncTrayHighlights();
      this.syncPreview();
      this.$refs.dialog.showModal();
    },
    close() {
      this.$refs.dialog.close();
      this.$refs.opener?.focus();
    },
    announce(msg) {
      if (this.$refs.status) this.$refs.status.textContent = msg;
    },
    selectGrid(event) {
      const btn = event?.currentTarget || this.$event?.currentTarget;
      const next = btn?.dataset?.grid;
      if (!next) return;
      this.grid = next;
      this.copied = false;
      this.syncInputsFromGrid();
      this.syncButtons();
      this.syncTrayHighlights();
      this.syncPreview();
      this.announce(`Selected ${this.slotsLabel()}`);
    },
    selectRatio(event) {
      const btn = event?.currentTarget || this.$event?.currentTarget;
      const next = btn?.dataset?.ratio;
      if (!next) return;
      this.ratio = next;
      this.copied = false;
      this.syncButtons();
      this.syncPreview();
      this.announce(next === "story" ? "Selected Story 9:16 format" : "Selected Landscape format");
    },
    toggleOptions() {
      if (this.$refs.ranksToggle) this.showRanks = !!this.$refs.ranksToggle.checked;
      if (this.$refs.titleToggle) this.showTitle = !!this.$refs.titleToggle.checked;
      this.copied = false;
      this.syncPreview();
    },
    applyCustomGrid() {
      const cols = Math.min(6, Math.max(1, parseInt(this.$refs.cols?.value || "3", 10) || 3));
      const rows = Math.min(6, Math.max(1, parseInt(this.$refs.rows?.value || "2", 10) || 2));
      this.grid = `${cols}x${rows}`;
      this.copied = false;
      this.syncButtons();
      this.syncTrayHighlights();
      this.syncPreview();
      this.announce(`Selected custom ${this.slotsLabel()}`);
    },
    syncInputsFromGrid() {
      const parts = this.grid.split("x");
      if (parts.length === 2 && this.$refs.cols && this.$refs.rows) {
        this.$refs.cols.value = parts[0];
        this.$refs.rows.value = parts[1];
      }
    },
    syncButtons() {
      const root = this.$refs.dialog || this.$root;
      if (!root) return;
      for (const btn of root.querySelectorAll("button[data-grid]")) {
        const active = btn.dataset.grid === this.grid;
        btn.setAttribute("aria-pressed", active ? "true" : "false");
        btn.classList.toggle("is-active", active);
      }
      for (const btn of root.querySelectorAll("button[data-ratio]")) {
        const active = btn.dataset.ratio === this.ratio;
        btn.setAttribute("aria-pressed", active ? "true" : "false");
        btn.classList.toggle("is-active", active);
      }
    },
    syncTrayHighlights() {
      if (!this.$refs.tray) return;
      const limit = this.slotCount();
      const items = Array.from(this.$refs.tray.querySelectorAll(":scope > li[data-grid-item]"));
      items.forEach((li, index) => {
        const inGrid = index < limit;
        const badge = li.querySelector("[data-slot-badge]");
        if (badge) {
          badge.textContent = inGrid ? String(index + 1) : "·";
          badge.classList.toggle("bg-brand-600", inGrid);
          badge.classList.toggle("bg-zinc-700", !inGrid);
        }
        li.classList.toggle("ring-2", inGrid);
        li.classList.toggle("ring-brand-500/60", inGrid);
        li.classList.toggle("opacity-55", !inGrid);
      });
      this.order = this.readTrayOrder();
    },
    resetOrder() {
      if (!this.$refs.tray) return;
      const byId = new Map();
      for (const li of this.$refs.tray.querySelectorAll(":scope > li[data-grid-item]")) {
        byId.set(li.dataset.gridItem, li);
      }
      for (const id of this.defaultOrder) {
        const li = byId.get(id);
        if (li) this.$refs.tray.appendChild(li);
      }
      this.copied = false;
      this.syncTrayHighlights();
      this.syncPreview();
      if (btn) btn.focus();
      const pos = Array.from(this.$refs.tray.children).indexOf(li) + 1;
      if (typeof this.announce === "function" && pos > 0) {
        this.announce(`Moved to slot ${pos}`);
      }
    },
    nudgeItem(event) {
      const ev = event || this.$event;
      const btn = ev?.currentTarget;
      const li = btn?.closest("li[data-grid-item]");
      if (!li || !this.$refs.tray) return;
      const dir = parseInt(btn.dataset.dir || "0", 10);
      if (dir < 0 && li.previousElementSibling) {
        this.$refs.tray.insertBefore(li, li.previousElementSibling);
      } else if (dir > 0 && li.nextElementSibling) {
        this.$refs.tray.insertBefore(li.nextElementSibling, li);
      } else {
        return;
      }
      this.copied = false;
      this.syncTrayHighlights();
      this.syncPreview();
      if (btn) btn.focus();
      const pos = Array.from(this.$refs.tray.children).indexOf(li) + 1;
      if (typeof this.announce === "function" && pos > 0) {
        this.announce(`Moved to slot ${pos}`);
      }
    },
    onDragStart(event) {
      const ev = event || this.$event;
      const li = ev?.currentTarget;
      if (!li) return;
      this.draggedId = li.dataset.gridItem;
      li.classList.add("opacity-40");
      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = "move";
        ev.dataTransfer.setData("text/plain", this.draggedId);
      }
    },
    onDragOver(event) {
      const ev = event || this.$event;
      ev?.preventDefault();
      const li = ev?.currentTarget;
      if (li && li.dataset.gridItem !== this.draggedId) {
        li.classList.add("border-brand-500");
      }
    },
    onDragLeave(event) {
      const ev = event || this.$event;
      ev?.currentTarget?.classList.remove("border-brand-500");
    },
    onDrop(event) {
      const ev = event || this.$event;
      ev?.preventDefault();
      const target = ev?.currentTarget;
      if (!target || !this.$refs.tray || !this.draggedId) return;
      target.classList.remove("border-brand-500");
      if (target.dataset.gridItem === this.draggedId) return;
      const source = this.$refs.tray.querySelector(
        `:scope > li[data-grid-item="${CSS.escape(this.draggedId)}"]`,
      );
      if (!source) return;
      const items = Array.from(this.$refs.tray.children);
      const fromIdx = items.indexOf(source);
      const toIdx = items.indexOf(target);
      if (fromIdx < toIdx) {
        this.$refs.tray.insertBefore(source, target.nextElementSibling);
      } else {
        this.$refs.tray.insertBefore(source, target);
      }
      this.copied = false;
      this.syncTrayHighlights();
      this.syncPreview();
      if (btn) btn.focus();
      const pos = Array.from(this.$refs.tray.children).indexOf(li) + 1;
      if (typeof this.announce === "function" && pos > 0) {
        this.announce(`Moved to slot ${pos}`);
      }
    },
    onDragEnd() {
      this.draggedId = null;
      if (!this.$refs.tray) return;
      for (const li of this.$refs.tray.querySelectorAll(":scope > li[data-grid-item]")) {
        li.classList.remove("opacity-40", "border-brand-500");
      }
      this.syncTrayHighlights();
    },
    cardQuery(extra) {
      const params = new URLSearchParams();
      params.set("grid", this.grid);
      if (this.ratio !== "landscape") params.set("ratio", this.ratio);
      if (this.showRanks) params.set("ranks", "1");
      if (!this.showTitle) params.set("title", "0");
      const custom = this.customItemsParam();
      if (custom) params.set("items", custom);
      const v = this.revision ? `${this.version}-${this.revision}` : this.version;
      if (v) params.set("v", v);
      if (extra) {
        for (const [k, val] of Object.entries(extra)) params.set(k, val);
      }
      return `${this.cardUrl}?${params.toString()}`;
    },
    syncPreview() {
      if (this.loaded && this.$refs.preview) {
        this.$refs.preview.src = this.previewSrc();
      }
    },
    shareUrl() {
      const params = new URLSearchParams();
      if (this.grid !== "fan") params.set("grid", this.grid);
      if (this.ratio !== "landscape") params.set("ratio", this.ratio);
      if (this.showRanks) params.set("ranks", "1");
      if (!this.showTitle) params.set("title", "0");
      const custom = this.customItemsParam();
      if (custom) params.set("items", custom);
      const qs = params.toString();
      return qs ? `${this.baseUrl}?${qs}` : this.baseUrl;
    },
    previewSrc() {
      return this.cardQuery();
    },
    downloadHref() {
      return this.cardQuery({ download: "1" });
    },
    xHref() {
      const u = encodeURIComponent(this.shareUrl());
      const t = encodeURIComponent(this.title);
      return `https://x.com/intent/tweet?text=${t}&url=${u}`;
    },
    facebookHref() {
      const u = encodeURIComponent(this.shareUrl());
      return `https://www.facebook.com/sharer/sharer.php?u=${u}`;
    },
    blueskyHref() {
      const text = encodeURIComponent(`${this.title} ${this.shareUrl()}`);
      return `https://bsky.app/intent/compose?text=${text}`;
    },
    redditHref() {
      const u = encodeURIComponent(this.shareUrl());
      const t = encodeURIComponent(this.title);
      return `https://www.reddit.com/submit?url=${u}&title=${t}`;
    },
    whatsappHref() {
      const text = encodeURIComponent(`${this.title} ${this.shareUrl()}`);
      return `https://wa.me/?text=${text}`;
    },
    linkedinHref() {
      const u = encodeURIComponent(this.shareUrl());
      return `https://www.linkedin.com/sharing/share-offsite/?url=${u}`;
    },
    copy() {
      const url = this.shareUrl();
      if (this.$refs.url) this.$refs.url.select();
      if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard
          .writeText(url)
          .then(() => {
            this.copied = true;
            setTimeout(() => (this.copied = false), 2000);
          })
          .catch(() => {});
      }
    },
    copyLabel() {
      return this.copied ? this.labels.copied : this.labels.copy;
    },
    nativeShare() {
      if (typeof navigator === "undefined" || !navigator.share) return;
      navigator
        .share({ title: this.title, text: this.title, url: this.shareUrl() })
        .catch(() => {});
    },
  }));

  // Drag-to-reorder for the list editor and owner list view (lists, poster grid, and table).
  window.Alpine.data("sortableList", () => ({
    init() {
      const el = this.$el;
      if (typeof window.Sortable === "undefined") return;
      window.Sortable.create(el, {
        handle: ".drag-handle",
        animation: 150,
        onEnd: (event) => {
          if (event.oldIndex === event.newIndex) return;
          const ids = Array.from(el.querySelectorAll(":scope > [data-item]")).map(
            (row) => row.dataset.item,
          );
          const token = document.querySelector('meta[name="csrf-token"]').content;
          const mode = el.dataset.mode || "edit";
          const listView = el.dataset.view || "standard";
          window.htmx.ajax("POST", el.dataset.url, {
            values: { item: ids, mode, list_view: listView },
            target: "#list-items",
            swap: "outerHTML",
            headers: { "X-CSRFToken": token },
          });
        },
      });
    },
  }));

  // "Pick for me" random movie picker (prefers unwatched movies when a checklist is active).
  window.Alpine.data("randomPicker", () => ({
    lastId: null,
    preferUnwatched: false,
    emptyMsg: "All watched!",
    init() {
      this.preferUnwatched = this.$el.dataset.preferUnwatched === "1";
      this.emptyMsg = this.$el.dataset.emptyMsg || "All watched!";
    },
    pick() {
      const container = document.getElementById("list-items");
      if (!container) return;
      const preferUnwatched = this.preferUnwatched;
      const nodes = Array.from(container.querySelectorAll("[data-item][data-title]"));
      if (!nodes.length) return;
      let pool = nodes;
      if (preferUnwatched) {
        const unwatched = nodes.filter((el) => {
          const cb = el.querySelector('[role="checkbox"]');
          if (cb) return cb.getAttribute("aria-checked") !== "true";
          return el.dataset.watched !== "1";
        });
        if (!unwatched.length) {
          if (this.$refs.result && this.$refs.link) {
            this.$refs.result.classList.remove("hidden");
            this.$refs.result.classList.add("inline-flex");
            this.$refs.link.textContent = this.emptyMsg;
            this.$refs.link.removeAttribute("href");
          }
          return;
        }
        pool = unwatched;
      }
      if (pool.length > 1 && this.lastId) {
        pool = pool.filter((el) => el.dataset.item !== this.lastId);
      }
      const chosen = pool[Math.floor(Math.random() * pool.length)];
      this.lastId = chosen.dataset.item;
      for (const el of nodes) {
        el.classList.remove("ring-2", "ring-emerald-500", "ring-offset-2");
      }
      chosen.classList.add("ring-2", "ring-emerald-500", "ring-offset-2");
      const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      chosen.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "center" });
      if (this.$refs.result && this.$refs.link) {
        this.$refs.result.classList.remove("hidden");
        this.$refs.result.classList.add("inline-flex");
        this.$refs.link.textContent = chosen.dataset.title || "";
        this.$refs.link.setAttribute("href", chosen.dataset.url || "#");
      }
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

// Mirror the chosen list view in localStorage alongside the server-side preference cookie.
document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.detail?.elt;
  if (!(target instanceof HTMLElement) || target.id !== "list-view") return;
  const view = target.dataset.view;
  if (!view) return;
  try {
    localStorage.setItem("tl_list_view", view);
  } catch (e) {}
});
