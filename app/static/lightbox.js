// Bildansicht als Overlay: Galerie-Bilder groß anzeigen und durchblättern
// (Pfeiltasten, Wischen, Klick auf die Pfeile; Esc oder Klick daneben schließt).

export function initLightbox(gallery) {
  const links = Array.from(gallery.querySelectorAll("a"));
  if (!links.length) return;
  let index = 0;

  const box = document.createElement("div");
  box.className = "lightbox";
  box.hidden = true;
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-modal", "true");
  box.setAttribute("aria-label", "Bildansicht");
  box.innerHTML = `
    <button type="button" class="lb-close" aria-label="Schließen">×</button>
    <button type="button" class="lb-prev" aria-label="Vorheriges Bild">‹</button>
    <figure class="lb-figure"><img class="lb-img" alt=""><figcaption class="lb-caption"></figcaption></figure>
    <button type="button" class="lb-next" aria-label="Nächstes Bild">›</button>`;
  document.body.appendChild(box);
  const img = box.querySelector(".lb-img");
  const caption = box.querySelector(".lb-caption");
  const prev = box.querySelector(".lb-prev");
  const next = box.querySelector(".lb-next");
  prev.hidden = next.hidden = links.length < 2;

  function show(i) {
    index = (i + links.length) % links.length;
    const link = links[index];
    img.src = link.href;
    img.alt = link.querySelector("img")?.alt || "";
    caption.textContent = (links.length > 1 ? `${index + 1} / ${links.length}` : "") +
      (link.title ? (links.length > 1 ? " · " : "") + link.title : "");
    // nächstes Bild schon laden
    if (links.length > 1) new Image().src = links[(index + 1) % links.length].href;
  }
  function open(i) {
    show(i);
    box.hidden = false;
    document.body.classList.add("lb-open");
    box.querySelector(".lb-close").focus();
  }
  function close() {
    box.hidden = true;
    document.body.classList.remove("lb-open");
    img.removeAttribute("src");
    links[index].focus();
  }

  links.forEach((link, i) => link.addEventListener("click", (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return; // neuer Tab bleibt möglich
    e.preventDefault();
    open(i);
  }));
  prev.addEventListener("click", () => show(index - 1));
  next.addEventListener("click", () => show(index + 1));
  box.querySelector(".lb-close").addEventListener("click", close);
  box.addEventListener("click", (e) => {
    if (e.target === box || e.target.classList.contains("lb-figure")) close();
  });
  document.addEventListener("keydown", (e) => {
    if (box.hidden) return;
    if (e.key === "Escape") close();
    else if (e.key === "ArrowLeft") show(index - 1);
    else if (e.key === "ArrowRight") show(index + 1);
  });

  let startX = null;
  box.addEventListener("touchstart", (e) => { startX = e.touches.length === 1 ? e.touches[0].clientX : null; }, { passive: true });
  box.addEventListener("touchend", (e) => {
    if (startX === null) return;
    const dx = e.changedTouches[0].clientX - startX;
    startX = null;
    if (Math.abs(dx) > 50) show(index + (dx < 0 ? 1 : -1));
  });
}
