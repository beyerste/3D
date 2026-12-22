// Stern an Kacheln und Detailseite: Modell als Favorit merken oder entfernen.
document.querySelectorAll("[data-favorite]").forEach((btn) => btn.addEventListener("click", async (e) => {
  e.stopPropagation();
  const on = btn.getAttribute("aria-pressed") !== "true";
  btn.disabled = true;
  const res = await fetch("/api/models/" + btn.dataset.favorite + "/favorit", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ favorite: on }),
  }).catch(() => null);
  btn.disabled = false;
  if (res?.ok) btn.setAttribute("aria-pressed", String(on));
  else btn.title = "Speichern fehlgeschlagen, bitte nochmal versuchen";
}));
