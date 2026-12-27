// Profilbild auswählen, Ausschnitt wählen und als quadratisches JPEG hochladen.
// Das Neuzeichnen macht große Fotos klein und entfernt Metadaten wie den Aufnahmeort.
const OUTPUT = 512;

const form = document.getElementById("avatar-form");
const input = form.querySelector("input[type=file]");
const editor = form.querySelector(".avatar-editor");
const canvas = editor.querySelector("canvas");
const zoom = editor.querySelector("input[type=range]");
const save = form.querySelector("button[type=submit]");
const problem = form.querySelector(".error");

let image = null;
let center = { x: 0, y: 0 }; // Mitte des Ausschnitts in Bildpunkten des Fotos

const side = () => Math.min(image.naturalWidth, image.naturalHeight) / Number(zoom.value);

function draw(target) {
  const s = side();
  const clamp = (value, max) => Math.min(Math.max(value, s / 2), max - s / 2);
  center = { x: clamp(center.x, image.naturalWidth), y: clamp(center.y, image.naturalHeight) };
  const ctx = target.getContext("2d");
  ctx.fillStyle = "#fff"; // JPEG kennt keine Transparenz
  ctx.fillRect(0, 0, target.width, target.height);
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(image, center.x - s / 2, center.y - s / 2, s, s, 0, 0, target.width, target.height);
}

function show(loaded) {
  image = loaded;
  editor.hidden = !image;
  save.disabled = !image;
  if (!image) return;
  zoom.value = 1;
  center = { x: image.naturalWidth / 2, y: image.naturalHeight / 2 };
  draw(canvas);
}

async function choose() {
  const file = input.files[0];
  problem.hidden = true;
  show(null);
  if (!file) return;
  const loaded = new Image();
  loaded.src = URL.createObjectURL(file);
  try {
    await loaded.decode();
    if (!loaded.naturalWidth) throw new Error("ohne Größe");
  } catch {
    if (input.files[0] === file) problem.hidden = false;
    return;
  } finally {
    URL.revokeObjectURL(loaded.src);
  }
  if (input.files[0] === file) show(loaded);
}

function move(dx, dy) {
  const scale = side() / canvas.getBoundingClientRect().width;
  center = { x: center.x - dx * scale, y: center.y - dy * scale };
  draw(canvas);
}

input.addEventListener("change", choose);
zoom.addEventListener("input", () => draw(canvas));

canvas.addEventListener("pointerdown", (e) => canvas.setPointerCapture(e.pointerId));
canvas.addEventListener("pointermove", (e) => {
  if (canvas.hasPointerCapture(e.pointerId)) move(e.movementX, e.movementY);
});
canvas.addEventListener("keydown", (e) => {
  const step = { ArrowLeft: [10, 0], ArrowRight: [-10, 0], ArrowUp: [0, 10], ArrowDown: [0, -10] }[e.key];
  if (!step) return;
  e.preventDefault();
  move(...step);
});

form.addEventListener("submit", (e) => {
  e.preventDefault();
  if (!image) return;
  const result = document.createElement("canvas");
  result.width = result.height = OUTPUT;
  draw(result);
  result.toBlob((blob) => {
    const files = new DataTransfer();
    files.items.add(new File([blob], "profilbild.jpg", { type: "image/jpeg" }));
    input.files = files.files;
    form.submit();
  }, "image/jpeg", 0.9);
});

// Nach „Zurück“ kann der Browser die alte Auswahl wiederherstellen
if (input.files.length) choose();
