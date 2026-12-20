// Farben aus 3MF-Projekten von Bambu Studio / OrcaSlicer und PrusaSlicer.
//
// Diese Slicer speichern die Farben nicht im 3MF-Standard (basematerials), sondern:
// - Filamentfarben: Metadata/project_settings.config (JSON, "filament_colour")
//   bzw. Metadata/Slic3r_PE.config ("; filament_colour = #..;#..")
// - Filament pro Objekt/Teil: Metadata/model_settings.config bzw. Metadata/Slic3r_PE_model.config
// - aufgemalte Farben pro Dreieck: Attribut paint_color bzw. slic3rpe:mmu_segmentation
//   (Dreiecks-Unterteilung, kodiert wie TriangleSelector in PrusaSlicer/Bambu Studio)
import * as THREE from "three";
import { unzipSync, strFromU8 } from "three/addons/libs/fflate.module.js";

const DEFAULT_FILAMENT = "#4f7cff";

// Liefert eine THREE.Group mit eingefärbten Meshes oder null, wenn die Datei keine Slicer-Farben hat.
export function parseSlicer3MF(buffer) {
  let zip;
  try {
    zip = unzipSync(new Uint8Array(buffer));
  } catch {
    return null;
  }
  const text = (name) => (zip[name] ? strFromU8(zip[name]) : null);
  const filaments = readFilamentColours(text);
  if (!filaments) return null;
  const extruders = readExtruders(text);

  const rootName = findRootModel(zip, text);
  if (!rootName) return null;
  const docs = {};
  const doc = (path) => {
    const name = path.replace(/^\//, "");
    if (!(name in docs)) {
      const xml = text(name);
      docs[name] = xml ? new DOMParser().parseFromString(xml, "application/xml") : null;
    }
    return docs[name];
  };
  const rootDoc = doc(rootName);
  if (!rootDoc) return null;

  const colors = filaments.map((c) => new THREE.Color(c));
  const colorOf = (extruder) => colors[extruder - 1] || colors[0] || new THREE.Color(DEFAULT_FILAMENT);
  const group = new THREE.Group();

  // Objekt-Element in einer Modelldatei finden.
  const objectIn = (d, id) => {
    for (const o of d.getElementsByTagName("object")) if (o.getAttribute("id") === String(id)) return o;
    return null;
  };

  // topId: Objekt-ID aus der Hauptdatei (dafür gilt das Objekt-Filament),
  // partId: ID des Mesh-Objekts (dafür gilt das Teil-Filament).
  function addObject(d, id, matrix, topId) {
    const obj = objectIn(d, id);
    if (!obj) return;
    const mesh = obj.getElementsByTagName("mesh")[0];
    if (mesh) {
      addMesh(mesh, matrix, topId ?? id, id);
      return;
    }
    for (const comp of obj.getElementsByTagName("component")) {
      const path = comp.getAttribute("p:path") || comp.getAttributeNS("http://schemas.microsoft.com/3dmanufacturing/production/2015/06", "path");
      const target = path ? doc(path) : d;
      if (!target) continue;
      const m = matrix.clone().multiply(parseTransform(comp.getAttribute("transform")));
      addObject(target, comp.getAttribute("objectid"), m, topId ?? id);
    }
  }

  function addMesh(mesh, matrix, topId, partId) {
    const vNodes = mesh.getElementsByTagName("vertex");
    const verts = new Float32Array(vNodes.length * 3);
    for (let i = 0; i < vNodes.length; i++) {
      const v = vNodes[i];
      verts[i * 3] = parseFloat(v.getAttribute("x"));
      verts[i * 3 + 1] = parseFloat(v.getAttribute("y"));
      verts[i * 3 + 2] = parseFloat(v.getAttribute("z"));
    }
    const tNodes = mesh.getElementsByTagName("triangle");
    const baseExtruder = (triIndex) => extruders.lookup(topId, partId, triIndex);
    const pos = [];
    const col = [];
    const pushTri = (a, b, c, color) => {
      pos.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
      for (let k = 0; k < 3; k++) col.push(color.r, color.g, color.b);
    };
    const vec = (i) => [verts[i * 3], verts[i * 3 + 1], verts[i * 3 + 2]];
    for (let t = 0; t < tNodes.length; t++) {
      const tn = tNodes[t];
      const a = vec(+tn.getAttribute("v1")), b = vec(+tn.getAttribute("v2")), c = vec(+tn.getAttribute("v3"));
      const base = baseExtruder(t);
      const paint = tn.getAttribute("paint_color") || tn.getAttribute("slic3rpe:mmu_segmentation");
      if (paint) {
        decodePaint(paint, a, b, c, (p, q, r, state) => pushTri(p, q, r, colorOf(state || base)));
      } else {
        pushTri(a, b, c, colorOf(base));
      }
    }
    if (!pos.length) return;
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    geometry.setAttribute("color", new THREE.Float32BufferAttribute(col, 3));
    geometry.applyMatrix4(matrix);
    if (matrix.determinant() < 0) flipWinding(geometry);
    geometry.computeVertexNormals();
    const material = new THREE.MeshStandardMaterial({ color: 0xffffff, vertexColors: true, flatShading: true });
    const m = new THREE.Mesh(geometry, material);
    m.userData.objectId = String(topId);
    group.add(m);
  }

  const build = rootDoc.getElementsByTagName("build")[0];
  if (!build) return null;
  for (const item of build.getElementsByTagName("item")) {
    addObject(rootDoc, item.getAttribute("objectid"), parseTransform(item.getAttribute("transform")), undefined);
  }
  if (!group.children.length) return null;
  group.userData.plates = readPlates(text, group);
  return group;
}

// Druckplatten aus Bambu Studio: [{ name, objectIds: Set }], nur bei mehr als einer Platte
// mit Inhalt.
function readPlates(text, group) {
  const cfg = text("Metadata/model_settings.config");
  if (!cfg) return [];
  const d = new DOMParser().parseFromString(cfg, "application/xml");
  const present = new Set(group.children.map((m) => m.userData.objectId));
  const plates = [];
  for (const plate of d.getElementsByTagName("plate")) {
    let id = "", name = "";
    for (const md of plate.children) {
      if (md.tagName !== "metadata") continue;
      if (md.getAttribute("key") === "plater_id") id = md.getAttribute("value");
      if (md.getAttribute("key") === "plater_name") name = (md.getAttribute("value") || "").trim();
    }
    const objectIds = new Set();
    for (const inst of plate.getElementsByTagName("model_instance")) {
      for (const md of inst.getElementsByTagName("metadata")) {
        if (md.getAttribute("key") === "object_id" && present.has(md.getAttribute("value"))) objectIds.add(md.getAttribute("value"));
      }
    }
    if (objectIds.size) plates.push({ name: name || "Platte " + (id || plates.length + 1), objectIds });
  }
  return plates.length > 1 ? plates : [];
}

function findRootModel(zip, text) {
  const rels = text("_rels/.rels");
  const m = rels && rels.match(/Target="([^"]+\.model)"/);
  if (m && zip[m[1].replace(/^\//, "")]) return m[1].replace(/^\//, "");
  return zip["3D/3dmodel.model"] ? "3D/3dmodel.model" : null;
}

function readFilamentColours(text) {
  const bambu = text("Metadata/project_settings.config");
  if (bambu) {
    try {
      const cfg = JSON.parse(bambu);
      const list = cfg.filament_colour || cfg.extruder_colour;
      if (Array.isArray(list) && list.length) return list.map(normalizeColour);
    } catch { /* kein JSON */ }
  }
  const prusa = text("Metadata/Slic3r_PE.config");
  if (prusa) {
    // Pro Extruder gilt extruder_colour, wenn gesetzt, sonst filament_colour.
    const read = (key) => {
      const m = prusa.match(new RegExp("^; " + key + " = (.*)$", "m"));
      return m ? m[1].split(";").map((s) => s.trim().replace(/"/g, "")) : [];
    };
    const ext = read("extruder_colour"), fil = read("filament_colour");
    const n = Math.max(ext.length, fil.length);
    const list = [];
    for (let i = 0; i < n; i++) list.push(normalizeColour(/^#[0-9a-f]{6}/i.test(ext[i] || "") ? ext[i] : fil[i]));
    if (list.length) return list;
  }
  return null;
}

function normalizeColour(c) {
  const m = /^#?([0-9a-f]{6})/i.exec(String(c || "").trim());
  return m ? "#" + m[1] : DEFAULT_FILAMENT;
}

// Filament (1-basiert) pro Objekt, Teil bzw. Dreiecksbereich.
function readExtruders(text) {
  const objects = new Map(); // topId -> extruder
  const parts = new Map(); // "topId/partId" -> extruder
  const ranges = new Map(); // topId -> [{first, last, extruder}]  (PrusaSlicer)
  const toInt = (v) => {
    const n = parseInt(v, 10);
    return Number.isFinite(n) && n > 0 ? n : 0;
  };
  const bambu = text("Metadata/model_settings.config");
  if (bambu) {
    const d = new DOMParser().parseFromString(bambu, "application/xml");
    for (const obj of d.getElementsByTagName("object")) {
      const id = obj.getAttribute("id");
      for (const md of obj.children) {
        if (md.tagName === "metadata" && md.getAttribute("key") === "extruder") objects.set(id, toInt(md.getAttribute("value")));
      }
      for (const part of obj.getElementsByTagName("part")) {
        for (const md of part.children) {
          if (md.tagName === "metadata" && md.getAttribute("key") === "extruder") parts.set(id + "/" + part.getAttribute("id"), toInt(md.getAttribute("value")));
        }
      }
    }
  }
  const prusa = text("Metadata/Slic3r_PE_model.config");
  if (prusa) {
    const d = new DOMParser().parseFromString(prusa, "application/xml");
    for (const obj of d.getElementsByTagName("object")) {
      const id = obj.getAttribute("id");
      for (const md of obj.children) {
        if (md.tagName === "metadata" && md.getAttribute("key") === "extruder") objects.set(id, toInt(md.getAttribute("value")));
      }
      const list = [];
      for (const vol of obj.getElementsByTagName("volume")) {
        let ext = 0;
        for (const md of vol.getElementsByTagName("metadata")) if (md.getAttribute("key") === "extruder") ext = toInt(md.getAttribute("value"));
        if (ext) list.push({ first: +vol.getAttribute("firstid"), last: +vol.getAttribute("lastid"), extruder: ext });
      }
      if (list.length) ranges.set(id, list);
    }
  }
  return {
    lookup(topId, partId, triIndex) {
      const p = parts.get(topId + "/" + partId);
      if (p) return p;
      const r = ranges.get(String(topId));
      if (r) for (const v of r) if (triIndex >= v.first && triIndex <= v.last) return v.extruder;
      return objects.get(String(topId)) || 1;
    },
  };
}

function parseTransform(s) {
  const m = new THREE.Matrix4();
  if (!s) return m;
  const t = s.trim().split(/\s+/).map(parseFloat);
  if (t.length < 12) return m;
  m.set(t[0], t[3], t[6], t[9], t[1], t[4], t[7], t[10], t[2], t[5], t[8], t[11], 0, 0, 0, 1);
  return m;
}

function flipWinding(geometry) {
  for (const name of ["position", "color"]) {
    const a = geometry.getAttribute(name).array;
    for (let i = 0; i < a.length; i += 9) {
      for (let k = 0; k < 3; k++) {
        const tmp = a[i + 3 + k];
        a[i + 3 + k] = a[i + 6 + k];
        a[i + 6 + k] = tmp;
      }
    }
  }
}

// Aufgemalte Farben eines Dreiecks dekodieren. emit(a, b, c, state) wird für jedes
// Teildreieck aufgerufen; state 0 heißt "Filament des Objekts/Teils".
export function decodePaint(str, a, b, c, emit) {
  // Hex-Ziffern von hinten nach vorn, jede Ziffer ein Nibble.
  let pos = str.length - 1;
  const nibble = () => {
    if (pos < 0) throw new Error("paint stream truncated");
    const ch = str.charCodeAt(pos--);
    if (ch >= 48 && ch <= 57) return ch - 48;
    if (ch >= 65 && ch <= 70) return ch - 55;
    if (ch >= 97 && ch <= 102) return ch - 87;
    throw new Error("bad paint digit");
  };
  const mid = (p, q) => [(p[0] + q[0]) / 2, (p[1] + q[1]) / 2, (p[2] + q[2]) / 2];
  const walk = (v, depth) => {
    const code = nibble();
    const splits = code & 0b11;
    if (splits === 0) {
      let state;
      if ((code & 0b1100) === 0b1100) {
        let next = nibble(), num = 0;
        while (next === 0b1111) { num++; next = nibble(); }
        state = next + 15 * num + 3;
      } else {
        state = code >> 2;
      }
      emit(v[0], v[1], v[2], state);
      return;
    }
    const side = code >> 2;
    if (depth > 30 || (splits === 3 && side !== 0) || side > 2) throw new Error("bad paint split");
    // Ecken so drehen, dass die besondere Seite vorn steht (wie TriangleSelector::perform_split).
    const r = [v[side], v[(side + 1) % 3], v[(side + 2) % 3]];
    let children;
    if (splits === 1) {
      const m = mid(r[2], r[1]);
      children = [[r[0], r[1], m], [m, r[2], r[0]]];
    } else if (splits === 2) {
      const mab = mid(r[1], r[0]), mac = mid(r[0], r[2]);
      children = [[r[0], mab, mac], [mab, r[1], mac], [r[1], r[2], mac]];
    } else {
      const mab = mid(r[1], r[0]), mbc = mid(r[2], r[1]), mca = mid(r[0], r[2]);
      children = [[r[0], mab, mca], [mab, r[1], mbc], [mbc, r[2], mca], [mab, mbc, mca]];
    }
    // Die Kinder stehen in umgekehrter Reihenfolge im Datenstrom.
    for (let i = children.length - 1; i >= 0; i--) walk(children[i], depth + 1);
  };
  const out = [];
  const collect = emit;
  emit = (p, q, r, state) => out.push([p, q, r, state]);
  try {
    walk([a, b, c], 0);
  } catch {
    collect(a, b, c, 0);
    return;
  }
  for (const t of out) collect(t[0], t[1], t[2], t[3]);
}
