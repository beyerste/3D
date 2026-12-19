// Tag-Eingabe mit Chips und Vorschlägen.
// Macht aus <input data-tag-input name="tags" value="A, B"> einen Chip-Editor.
// Der Wert des ursprünglichen Feldes bleibt eine komma-getrennte Liste.

let tagCache = null;
export async function loadTags() {
  if (!tagCache) {
    tagCache = fetch("/api/tags").then((r) => r.json()).then((d) => d.tags).catch(() => []);
  }
  return tagCache;
}

const norm = (s) => s.normalize("NFC").replace(/\s+/g, " ").trim().toLowerCase();

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

export class TagEditor {
  constructor(input, { onChange, popular = 10 } = {}) {
    this.input = input;
    this.onChange = onChange;
    this.popularCount = popular;
    this.tags = input.value.split(",").map((t) => t.replace(/\s+/g, " ").trim()).filter(Boolean);
    this.all = [];
    this.active = -1;

    input.type = "hidden";
    this.root = el("div", "tag-editor");
    this.box = el("div", "tag-box");
    this.field = el("input", "tag-field");
    this.field.type = "text";
    this.field.placeholder = input.dataset.placeholder || "Tag eingeben …";
    this.field.setAttribute("autocomplete", "off");
    this.field.setAttribute("aria-label", "Tag hinzufügen");
    this.menu = el("ul", "tag-menu");
    this.menu.hidden = true;
    this.popular = el("div", "tag-popular");
    this.box.append(this.field);
    this.root.append(this.box, this.menu, this.popular);
    input.after(this.root);

    this.box.addEventListener("click", () => this.field.focus());
    this.field.addEventListener("input", () => this.showMenu());
    this.field.addEventListener("focus", () => this.showMenu());
    this.field.addEventListener("blur", () => setTimeout(() => this.hideMenu(), 150));
    this.field.addEventListener("keydown", (e) => this.onKey(e));
    this.render();
    loadTags().then((all) => { this.all = all; this.renderPopular(); });
  }

  has(name) { return this.tags.some((t) => norm(t) === norm(name)); }

  add(name) {
    name = name.replace(/,/g, " ").replace(/\s+/g, " ").trim();
    if (!name) return;
    const known = this.all.find((t) => norm(t.name) === norm(name));
    if (known) name = known.name;
    if (!this.has(name)) this.tags.push(name);
    this.field.value = "";
    this.changed();
  }

  remove(name) {
    this.tags = this.tags.filter((t) => norm(t) !== norm(name));
    this.changed();
  }

  changed() {
    this.input.value = this.tags.join(", ");
    this.render();
    this.renderPopular();
    this.showMenu();
    this.onChange?.(this.tags);
  }

  render() {
    this.box.querySelectorAll(".chip-tag").forEach((c) => c.remove());
    for (const t of this.tags) {
      const chip = el("span", "chip-tag", t);
      const x = el("button", "chip-x", "×");
      x.type = "button";
      x.title = "„" + t + "“ entfernen";
      x.addEventListener("click", (e) => { e.stopPropagation(); this.remove(t); this.field.focus(); });
      chip.append(x);
      this.box.insertBefore(chip, this.field);
    }
  }

  renderPopular() {
    this.popular.replaceChildren();
    const top = this.all
      .filter((t) => !this.has(t.name))
      .sort((a, b) => b.count - a.count)
      .slice(0, this.popularCount);
    if (!top.length) return;
    this.popular.append(el("span", "muted small", "Häufig: "));
    for (const t of top) {
      const b = el("button", "tag-suggest", "+ " + t.name);
      b.type = "button";
      b.addEventListener("click", () => this.add(t.name));
      this.popular.append(b);
    }
  }

  matches() {
    const q = norm(this.field.value);
    const list = this.all.filter((t) => !this.has(t.name) && (!q || norm(t.name).includes(q)));
    list.sort((a, b) => (norm(b.name).startsWith(q) - norm(a.name).startsWith(q)) || b.count - a.count);
    const out = list.slice(0, 8).map((t) => ({ name: t.name, count: t.count }));
    if (q && !this.all.some((t) => norm(t.name) === q) && !this.has(this.field.value)) {
      out.push({ name: this.field.value.trim(), isNew: true });
    }
    return out;
  }

  showMenu() {
    if (document.activeElement !== this.field) return;
    this.items = this.matches();
    this.active = this.field.value.trim() && this.items.length ? 0 : -1;
    this.menu.replaceChildren();
    for (const [i, item] of this.items.entries()) {
      const li = el("li", i === this.active ? "active" : "");
      li.append(item.isNew ? "Neuer Tag: „" + item.name + "“" : item.name);
      if (!item.isNew) li.append(el("span", "count", String(item.count)));
      li.addEventListener("mousedown", (e) => { e.preventDefault(); this.add(item.name); });
      this.menu.append(li);
    }
    this.menu.hidden = this.items.length === 0;
  }

  hideMenu() { this.menu.hidden = true; }

  onKey(e) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!this.items?.length) return;
      e.preventDefault();
      const n = this.items.length;
      this.active = (this.active + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
      [...this.menu.children].forEach((li, i) => li.classList.toggle("active", i === this.active));
    } else if (e.key === "Enter" || e.key === "," || (e.key === "Tab" && this.field.value.trim())) {
      if (!this.field.value.trim() && e.key === "Enter") return; // leeres Enter: Formular normal absenden
      e.preventDefault();
      const pick = this.active >= 0 ? this.items[this.active].name : this.field.value;
      this.add(pick);
    } else if (e.key === "Backspace" && !this.field.value && this.tags.length) {
      this.remove(this.tags[this.tags.length - 1]);
    } else if (e.key === "Escape") {
      this.hideMenu();
    }
  }

  // Noch getippten Text übernehmen (z. B. vor dem Speichern)
  commitPending() {
    if (this.field.value.trim()) this.add(this.field.value);
  }
}

export function enhanceAll(root = document) {
  for (const input of root.querySelectorAll("input[data-tag-input]")) {
    const editor = new TagEditor(input);
    input.form?.addEventListener("submit", () => editor.commitPending());
  }
}
