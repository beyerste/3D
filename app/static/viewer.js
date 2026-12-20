// 3D-Vorschau für STL, 3MF und OBJ mit three.js.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { ThreeMFLoader } from "three/addons/loaders/3MFLoader.js";
import { OBJLoader } from "three/addons/loaders/OBJLoader.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { parseSlicer3MF } from "./slicer3mf.js";

export const SUPPORTED = ["stl", "3mf", "obj"];
const DEFAULT_COLOR = 0x4f7cff;

export async function loadObject(url, ext) {
  const buffer = await (await fetch(url)).arrayBuffer();
  if (ext === "stl") {
    const geometry = new STLLoader().parse(buffer);
    geometry.computeVertexNormals();
    const color = geometry.hasColors ? 0xffffff : DEFAULT_COLOR;
    const material = new THREE.MeshStandardMaterial({ color, vertexColors: !!geometry.hasColors, metalness: 0.05, roughness: 0.6 });
    const group = new THREE.Group();
    group.add(new THREE.Mesh(geometry, material));
    return group;
  }
  if (ext === "3mf") {
    // Projekte aus Bambu Studio/PrusaSlicer: Filamentfarben und aufgemalte Farben übernehmen.
    const colored = parseSlicer3MF(buffer);
    if (colored) return colored;
    const group = new ThreeMFLoader().parse(buffer);
    group.traverse((o) => {
      if (o.isMesh) {
        o.geometry.computeVertexNormals();
        const m = o.material;
        const plain = !m || (m.color && m.color.getHex() === 0xffffff && !m.vertexColors);
        if (plain) o.material = new THREE.MeshStandardMaterial({ color: DEFAULT_COLOR, metalness: 0.05, roughness: 0.6 });
        o.material.side = THREE.DoubleSide;
      }
    });
    return group;
  }
  if (ext === "obj") {
    const group = new OBJLoader().parse(new TextDecoder().decode(buffer));
    group.traverse((o) => {
      if (o.isMesh) o.material = new THREE.MeshStandardMaterial({ color: DEFAULT_COLOR, metalness: 0.05, roughness: 0.6 });
    });
    return group;
  }
  throw new Error("Format nicht unterstützt: " + ext);
}

// Darstellungs-Optionen (Farbe, Material, Licht, Schatten, Druckbett).
export const COLORS = [
  { id: "original", name: "Original" },
  { id: "#4f7cff", name: "Blau" },
  { id: "#e8e8e8", name: "Weiß" },
  { id: "#2b2b2b", name: "Schwarz" },
  { id: "#8a8f99", name: "Grau" },
  { id: "#d93b3b", name: "Rot" },
  { id: "#f28c28", name: "Orange" },
  { id: "#f2c230", name: "Gelb" },
  { id: "#3aa655", name: "Grün" },
  { id: "#8e5bd6", name: "Lila" },
];
export const MATERIALS = {
  matt: { name: "Matt", roughness: 0.85, metalness: 0 },
  glaenzend: { name: "Glänzend", roughness: 0.32, metalness: 0 },
  seide: { name: "Seide", roughness: 0.3, metalness: 0.35 },
};
export const LIGHTS = {
  studio: { name: "Studio", hemi: 0.8, key: 2.4, fill: 0.5, env: 0.25, keyPos: [-0.7, 1.6, 0.9] },
  weich: { name: "Weich", hemi: 1.4, key: 1.1, fill: 0.7, env: 0.45, keyPos: [-0.3, 1.8, 0.6] },
  kontrast: { name: "Kontrast", hemi: 0.5, key: 3.2, fill: 0.25, env: 0.15, keyPos: [-1.4, 0.9, 0.3] },
};
// Druckbetten in mm (Breite x Tiefe).
export const BEDS = {
  none: { name: "Kein Druckbett" },
  raster: { name: "Nur Raster" },
  a1mini: { name: "Bambu Lab A1 mini (180 × 180)", w: 180, d: 180 },
  bambu256: { name: "Bambu Lab A1 / P1 / X1 (256 × 256)", w: 256, d: 256 },
  h2d: { name: "Bambu Lab H2D (350 × 320)", w: 350, d: 320 },
  mk4: { name: "Prusa MK4 (250 × 210)", w: 250, d: 210 },
  coreone: { name: "Prusa Core One (250 × 220)", w: 250, d: 220 },
  mini: { name: "Prusa MINI (180 × 180)", w: 180, d: 180 },
  ender3: { name: "Creality Ender-3 (220 × 220)", w: 220, d: 220 },
  k1: { name: "Creality K1 (220 × 220)", w: 220, d: 220 },
  k1max: { name: "Creality K1 Max (300 × 300)", w: 300, d: 300 },
};
export const DEFAULT_SETTINGS = { color: "original", material: "matt", light: "studio", shadow: true, bed: "raster" };

export class Viewer {
  constructor(container, { width, height, preserveDrawingBuffer = false, settings = {} } = {}) {
    this.container = container;
    this.settings = { ...DEFAULT_SETTINGS, ...settings };
    this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer, alpha: false });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFShadowMap;
    this.fixedSize = width && height ? { width, height } : null;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0xf1f3f6);
    // Weiches Umgebungslicht (Spiegelungen für glänzende und seidige Materialien).
    const pmrem = new THREE.PMREMGenerator(this.renderer);
    this.scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    pmrem.dispose();
    this.camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100000);
    this.hemi = new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1);
    this.scene.add(this.hemi);
    // Hauptlicht steht fest über dem Modell und wirft den Schatten.
    this.key = new THREE.DirectionalLight(0xffffff, 2);
    this.key.castShadow = true;
    this.key.shadow.mapSize.set(2048, 2048);
    this.key.shadow.bias = -0.0005;
    this.key.shadow.normalBias = 0.02;
    this.scene.add(this.key, this.key.target);
    // Fülllicht wandert mit der Kamera, damit die Vorderseite nie ganz dunkel ist.
    this.fill = new THREE.DirectionalLight(0xffffff, 0.6);
    this.fill.position.set(-0.5, 0.3, 1);
    this.camera.add(this.fill);
    this.scene.add(this.camera);
    this.ground = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.ShadowMaterial({ opacity: 0.22 }));
    this.ground.rotation.x = -Math.PI / 2;
    this.ground.receiveShadow = true;
    this.scene.add(this.ground);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.addEventListener("change", () => this.render());
    container.append(this.renderer.domElement);
    this.resize();
    if (!this.fixedSize) {
      this._ro = new ResizeObserver(() => this.resize());
      this._ro.observe(container);
    }
    this._applyLight();
  }

  resize() {
    const { width, height } = this.fixedSize || { width: this.container.clientWidth, height: this.container.clientHeight };
    this.renderer.setSize(width, height, !this.fixedSize ? true : false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.render();
  }

  setObject(object) {
    if (this.object) {
      this.scene.remove(this.object);
      this.object.traverse((o) => {
        if (o.isMesh) {
          o.geometry.dispose();
          if (o.material !== o.userData.originalMaterial) o.material.dispose?.();
          o.userData.originalMaterial?.dispose?.();
        }
      });
    }
    // 3D-Druckdateien sind Z-oben, three.js ist Y-oben.
    object.rotation.x = -Math.PI / 2;
    const pivot = new THREE.Group();
    pivot.add(object);
    pivot.traverse((o) => {
      if (o.isMesh) {
        o.userData.originalMaterial = o.material;
        o.castShadow = true;
        o.receiveShadow = true;
      }
    });
    this.object = pivot;
    this.plates = object.userData.plates || [];
    this.plate = this.plates.length ? 0 : -1;
    this.scene.add(pivot);
    this._applyMaterial();
    this._applyPlate();
    this._frame();
  }

  // Mehrere Druckplatten (Bambu Studio): Index der Platte oder -1 für alle.
  showPlate(index) {
    if (!this.object) return;
    this.plate = index;
    this._applyPlate();
    this._frame();
  }

  _applyPlate() {
    const plate = this.plates[this.plate];
    this.object.traverse((o) => {
      if (o.isMesh) o.visible = !plate || !o.userData.objectId || plate.objectIds.has(o.userData.objectId);
    });
  }

  // Sichtbare Teile auf den Boden stellen, zentrieren und die Kamera ausrichten.
  _frame() {
    const pivot = this.object;
    pivot.position.set(0, 0, 0);
    pivot.updateMatrixWorld(true);
    const box = new THREE.Box3();
    pivot.traverse((o) => {
      if (o.isMesh && o.visible) {
        o.geometry.computeBoundingBox();
        box.union(o.geometry.boundingBox.clone().applyMatrix4(o.matrixWorld));
      }
    });
    if (box.isEmpty()) box.set(new THREE.Vector3(), new THREE.Vector3());
    const center = box.getCenter(new THREE.Vector3());
    pivot.position.set(-center.x, -box.min.y, -center.z);
    const size = box.getSize(new THREE.Vector3());
    this.size = size;
    const radius = Math.max(size.length() / 2, 1);
    this.radius = radius;
    this._applyLight();
    this._buildBed();
    const target = new THREE.Vector3(0, size.y / 2, 0);
    const dist = radius / Math.sin((this.camera.fov * Math.PI) / 360) * 1.05;
    this.camera.position.copy(target).add(new THREE.Vector3(0.8, 0.65, 1).normalize().multiplyScalar(dist));
    this.camera.near = dist / 100;
    this.camera.far = dist * 100;
    this.camera.updateProjectionMatrix();
    this.controls.target.copy(target);
    this.controls.update();
    this.render();
  }

  // Abmessungen des Modells in mm: Breite (X), Tiefe (Y), Höhe (Z) wie im Slicer.
  dimensions() {
    if (!this.size) return null;
    return { x: this.size.x, y: this.size.z, z: this.size.y };
  }

  // Passt die Grundfläche aufs gewählte Druckbett (auch um 90° gedreht)?
  fitsBed() {
    const bed = BEDS[this.settings.bed];
    const d = this.dimensions();
    if (!bed || !bed.w || !d) return null;
    return (d.x <= bed.w && d.y <= bed.d) || (d.x <= bed.d && d.y <= bed.w);
  }

  setSettings(changes) {
    const old = this.settings;
    this.settings = { ...old, ...changes };
    if (!this.object) return;
    if (changes.color !== undefined || changes.material !== undefined) this._applyMaterial();
    if (changes.light !== undefined || changes.shadow !== undefined) this._applyLight();
    if (changes.bed !== undefined) this._buildBed();
    this.render();
  }

  // Hat die Datei eigene Farben (z. B. mehrfarbige 3MF)?
  hasOwnColors() {
    let own = false;
    this.object?.traverse((o) => {
      const m = o.userData?.originalMaterial;
      if (m && (m.vertexColors || m.map || (m.color && m.color.getHex() !== DEFAULT_COLOR))) own = true;
    });
    return own;
  }

  _applyMaterial() {
    const preset = MATERIALS[this.settings.material] || MATERIALS.matt;
    const original = this.settings.color === "original";
    this.object.traverse((o) => {
      if (!o.isMesh) return;
      const orig = o.userData.originalMaterial;
      if (o.material !== orig) o.material.dispose?.();
      const m = new THREE.MeshStandardMaterial({
        color: original && orig?.color ? orig.color.clone() : new THREE.Color(original ? DEFAULT_COLOR : this.settings.color),
        map: original ? orig?.map || null : null,
        vertexColors: original && !!orig?.vertexColors,
        roughness: preset.roughness,
        metalness: preset.metalness,
        side: THREE.DoubleSide,
        flatShading: !!orig?.flatShading,
      });
      o.material = m;
    });
  }

  _applyLight() {
    const p = LIGHTS[this.settings.light] || LIGHTS.studio;
    this.hemi.intensity = p.hemi;
    this.key.intensity = p.key;
    this.fill.intensity = p.fill;
    this.scene.environmentIntensity = p.env;
    const r = this.radius || 50;
    const h = this.size ? this.size.y / 2 : 0;
    const dir = new THREE.Vector3(...p.keyPos).normalize();
    this.key.target.position.set(0, h, 0);
    this.key.position.copy(dir.multiplyScalar(r * 4)).add(this.key.target.position);
    // Schattenbereich so groß, dass auch lange Schatten bei flachem Licht hineinpassen.
    const flat = Math.hypot(p.keyPos[0], p.keyPos[2]) / p.keyPos[1];
    const ext = r * Math.min(1.3 + flat * 1.2, 4);
    const cam = this.key.shadow.camera;
    cam.left = cam.bottom = -ext;
    cam.right = cam.top = ext;
    cam.near = r * 0.5;
    cam.far = r * 8;
    cam.updateProjectionMatrix();
    this.key.castShadow = !!this.settings.shadow;
    this.ground.visible = !!this.settings.shadow;
    this._sizeGround();
  }

  _sizeGround() {
    const bed = BEDS[this.settings.bed];
    const r = this.radius || 50;
    this.ground.scale.setScalar(Math.max(r * 8, (bed?.w || 0) * 1.5, (bed?.d || 0) * 1.5));
  }

  _buildBed() {
    if (this.bed) {
      this.scene.remove(this.bed);
      this.bed.traverse((o) => { o.geometry?.dispose(); o.material?.dispose?.(); });
      this.bed = null;
    }
    const kind = this.settings.bed;
    const r = this.radius || 50;
    this._sizeGround();
    if (kind === "none") return;
    if (kind === "raster" || !BEDS[kind]?.w) {
      this.bed = new THREE.GridHelper(Math.ceil(r * 3 / 10) * 10, 20, 0xc5cad3, 0xdfe3e8);
      this.bed.position.y = 0.01;
      this.scene.add(this.bed);
      return;
    }
    const { w, d } = BEDS[kind];
    const tooBig = this.fitsBed() === false;
    const group = new THREE.Group();
    // Platte etwas unter dem Modell, damit nichts flimmert.
    const plate = new THREE.Mesh(
      new THREE.PlaneGeometry(w, d),
      new THREE.MeshStandardMaterial({ color: tooBig ? 0xd93b3b : 0x3c4048, roughness: 0.8, metalness: 0.1, transparent: true, opacity: tooBig ? 0.22 : 0.18, depthWrite: false }),
    );
    plate.rotation.x = -Math.PI / 2;
    plate.position.y = -0.05;
    plate.receiveShadow = true;
    group.add(plate);
    // 10-mm-Raster, jede 50-mm-Linie kräftiger, dazu der Rand.
    const fine = [], bold = [];
    for (let x = 0; x <= w + 0.001; x += 10) {
      const X = x - w / 2;
      (Math.round(x) % 50 === 0 ? bold : fine).push(X, 0, -d / 2, X, 0, d / 2);
    }
    for (let z = 0; z <= d + 0.001; z += 10) {
      const Z = z - d / 2;
      (Math.round(z) % 50 === 0 ? bold : fine).push(-w / 2, 0, Z, w / 2, 0, Z);
    }
    const lines = (pts, color) => {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
      return new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color }));
    };
    group.add(lines(fine, 0xd3d7de), lines(bold, 0xaab1bc));
    const edge = [-w / 2, 0, -d / 2, w / 2, 0, -d / 2, w / 2, 0, -d / 2, w / 2, 0, d / 2,
      w / 2, 0, d / 2, -w / 2, 0, d / 2, -w / 2, 0, d / 2, -w / 2, 0, -d / 2];
    group.add(lines(edge, tooBig ? 0xd93b3b : 0x5b6370));
    group.position.y = 0.02;
    group.renderOrder = -1;
    this.bed = group;
    this.scene.add(group);
  }

  render() {
    this.renderer.render(this.scene, this.camera);
  }

  animate() {
    const loop = () => {
      this._raf = requestAnimationFrame(loop);
      if (this.controls.update()) this.render();
    };
    loop();
  }

  async toBlob() {
    this.render();
    return await new Promise((res) => this.renderer.domElement.toBlob(res, "image/png"));
  }

  dispose() {
    cancelAnimationFrame(this._raf);
    this._ro?.disconnect();
    this.setObject(new THREE.Group());
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }
}

export function extOf(name) {
  const i = name.lastIndexOf(".");
  return i < 0 ? "" : name.slice(i + 1).toLowerCase();
}
