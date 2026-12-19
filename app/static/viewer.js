// 3D-Vorschau für STL, 3MF und OBJ mit three.js.
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { STLLoader } from "three/addons/loaders/STLLoader.js";
import { ThreeMFLoader } from "three/addons/loaders/3MFLoader.js";
import { OBJLoader } from "three/addons/loaders/OBJLoader.js";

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

export class Viewer {
  constructor(container, { width, height, preserveDrawingBuffer = false } = {}) {
    this.container = container;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer, alpha: false });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.fixedSize = width && height ? { width, height } : null;
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0xf1f3f6);
    this.camera = new THREE.PerspectiveCamera(40, 1, 0.1, 100000);
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.8);
    sun.position.set(1, 2, 1.5);
    this.camera.add(sun);
    this.scene.add(this.camera);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.addEventListener("change", () => this.render());
    container.append(this.renderer.domElement);
    this.resize();
    if (!this.fixedSize) {
      this._ro = new ResizeObserver(() => this.resize());
      this._ro.observe(container);
    }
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
      this.object.traverse((o) => { if (o.isMesh) { o.geometry.dispose(); o.material.dispose?.(); } });
    }
    if (this.grid) this.scene.remove(this.grid);
    // 3D-Druckdateien sind Z-oben, three.js ist Y-oben.
    object.rotation.x = -Math.PI / 2;
    const pivot = new THREE.Group();
    pivot.add(object);
    pivot.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(pivot);
    const center = box.getCenter(new THREE.Vector3());
    pivot.position.set(-center.x, -box.min.y, -center.z);
    const size = box.getSize(new THREE.Vector3());
    const radius = Math.max(size.length() / 2, 1);
    this.grid = new THREE.GridHelper(Math.ceil(radius * 3 / 10) * 10, 20, 0xc5cad3, 0xdfe3e8);
    this.scene.add(this.grid);
    this.object = pivot;
    this.scene.add(pivot);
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
