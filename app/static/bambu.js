// „In Bambu Studio öffnen“: Bambu Studio lädt die 3MF selbst herunter und kennt keine Anmeldung.
// Deshalb holen wir zuerst einen kurzlebigen, signierten Download-Link und reichen ihn weiter.

function bambuUrl(fileUrl, name) {
  const target = fileUrl + "&name=" + name; // Bambu Studio liest den Dateinamen aus „&name=“
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  // Bambu Studio registriert auf dem Mac ein eigenes Schema, unter Windows/Linux „bambustudio://open?file=“.
  return isMac
    ? "bambustudioopen://" + encodeURIComponent(target)
    : "bambustudio://open?file=" + encodeURIComponent(target);
}

for (const button of document.querySelectorAll("[data-bambu-file]")) {
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const res = await fetch("/api/files/" + button.dataset.bambuFile + "/link", { method: "POST" });
      if (!res.ok) throw new Error(res.status);
      const data = await res.json();
      // Relativ zur aktuellen Seite auflösen, damit der Link auch hinter dem Reverse-Proxy stimmt.
      const absolute = new URL(data.url, location.href).href;
      location.href = bambuUrl(absolute, data.name);
    } catch (err) {
      alert("Der Link für Bambu Studio konnte nicht erstellt werden.");
    } finally {
      setTimeout(() => { button.disabled = false; }, 1500);
    }
  });
}
