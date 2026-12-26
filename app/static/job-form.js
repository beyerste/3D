// Druckauftrag: nur die Spulen des gewählten Producers anbieten.
// Die Gruppen werden entfernt statt versteckt, weil Safari versteckte Einträge in Auswahllisten trotzdem zeigt.
for (const producer of document.querySelectorAll("form select[name=producer_id]")) {
  const lists = [...producer.form.querySelectorAll("select[name=filament_wahl]")].map((select) => ({
    select,
    groups: [...select.querySelectorAll("optgroup")],
  }));
  const update = () => {
    for (const { select, groups } of lists) {
      const chosen = select.value;
      for (const group of groups) group.remove();
      select.append(...groups.filter((g) => !producer.value || g.dataset.producer === producer.value));
      select.value = chosen;
      if (select.selectedIndex < 0) select.value = "vorlage"; // Spule eines anderen Producers
    }
  };
  producer.addEventListener("change", update);
  for (const { select } of lists) {
    select.addEventListener("change", () => {
      // Wer zuerst eine Spule aussucht, hat damit auch den Producer gewählt
      const group = select.selectedOptions[0].closest("optgroup");
      if (group && !producer.value) {
        producer.value = group.dataset.producer;
        update();
      }
    });
  }
  update();
}
