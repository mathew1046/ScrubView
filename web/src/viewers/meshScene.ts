import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import type { ImagingCase } from "../fixture";
import type { Camera, CaseView, Point3 } from "../types";
import { placeMarker, type Bindings, type Viewer } from "./useViewer";

interface Surface { positions: number[]; indices: number[] }
const colors: Record<string, number> = { alpha: 0xeeab66, beta: 0x89acf2, body: 0x7dcab6 };

export async function createScene(element: HTMLDivElement, marker: HTMLSpanElement, imaging: ImagingCase,
  bindings: Bindings, lifetime: AbortSignal): Promise<Viewer> {
  const surfaces = await Promise.all(imaging.manifest.meshes.map(async ({ id, url }) => {
    const response = await fetch(imaging.assetUrl(url), { signal: lifetime });
    if (!response.ok) throw new Error("Could not load the " + id + " surface (HTTP " + response.status + ").");
    const data: Surface = await response.json();
    return { id, data };
  }));
  lifetime.throwIfAborted();
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  const canvas = renderer.domElement;
  element.append(canvas);
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 4000);
  camera.position.set(0, 0, 250);
  let controls: OrbitControls;
  const meshes = surfaces.map(({ id, data }) => {
    const positions = new Float32Array(data.positions.length);
    for (let i = 0; i < positions.length; i += 3) {
      positions.set(imaging.toScene([data.positions[i], data.positions[i + 1], data.positions[i + 2]]), i);
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geometry.setIndex(data.indices);
    geometry.computeVertexNormals();
    const body = id === "body";
    const material = new THREE.MeshPhongMaterial({
      color: colors[id] ?? colors.body, shininess: body ? 48 : 32,
      transparent: body, opacity: body ? 0.22 : 1, depthWrite: !body, side: THREE.DoubleSide,
    });
    const mesh = new THREE.Mesh(geometry, material);
    mesh.name = id;
    scene.add(mesh);
    return mesh;
  });
  scene.add(new THREE.HemisphereLight(0xf1fff9, 0x426967, 1.6));
  const key = new THREE.DirectionalLight(0xffffff, 2.3);
  key.position.set(-120, 150, 200);
  scene.add(key);
  const rim = new THREE.DirectionalLight(0x9fe6db, 1.5);
  rim.position.set(120, 30, -180);
  scene.add(rim);

  let selected: THREE.Vector3 | null = null;
  function draw() {
    renderer.render(scene, camera);
    const ndc = selected?.clone().project(camera);
    const visible = ndc && Math.abs(ndc.x) <= 1 && Math.abs(ndc.y) <= 1 && Math.abs(ndc.z) <= 1;
    placeMarker(marker, visible ? [(1 + ndc.x) * element.clientWidth / 2, (1 - ndc.y) * element.clientHeight / 2] : undefined);
  }
  function resize() {
    const { clientWidth: w, clientHeight: h } = element;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    draw();
  }
  resize();
  const observer = new ResizeObserver(resize);
  observer.observe(element);

  function pose(): Camera {
    return {
      position: camera.position.toArray(), target: controls.target.toArray(), up: camera.up.toArray(),
      fov_deg: camera.fov, zoom: camera.zoom, visible_mesh_ids: meshes.filter((item) => item.visible).map((item) => item.name),
    };
  }

  function fitOpeningCamera(): Camera | undefined {
    const visible = meshes.filter((mesh) => mesh.visible);
    const bounds = new THREE.Box3();
    for (const mesh of visible) bounds.expandByObject(mesh);
    if (bounds.isEmpty()) return;
    const center = bounds.getCenter(new THREE.Vector3());
    const inverseRotation = camera.quaternion.clone().invert();
    const point = new THREE.Vector3();
    // Fit the projected surface itself. The corners of its bounding box lie
    // outside the ellipsoid and would leave too much space around the model.
    const slope = Math.tan(THREE.MathUtils.degToRad(camera.getEffectiveFOV()) / 2) * 0.75;
    let distance = 0;
    for (const mesh of visible) {
      const vertices = mesh.geometry.getAttribute("position");
      for (let i = 0; i < vertices.count; i++) {
        point.fromBufferAttribute(vertices, i).applyMatrix4(mesh.matrixWorld).sub(center).applyQuaternion(inverseRotation);
        distance = Math.max(distance, point.z + Math.max(Math.abs(point.y), Math.abs(point.x) / camera.aspect) / slope);
      }
    }
    const offset = camera.position.clone().sub(controls.target);
    // The canonical starting pose already frames this case at most aspect ratios.
    if (Math.abs(offset.length() - distance) < distance * 0.03 && controls.target.distanceTo(center) < distance * 0.015) return;
    return { ...pose(), position: offset.setLength(distance).add(center).toArray(), target: center.toArray() };
  }

  let gesturing = false;
  let changed = false;
  let pointerStart: [number, number] | null = null;
  let moved = false;
  let wheelTimer: number | undefined;
  const capture = { capture: true, signal: lifetime };
  canvas.addEventListener("pointerdown", (event) => {
    if (!bindings.interactive()) { event.stopImmediatePropagation(); return; }
    clearTimeout(wheelTimer);
    if (!pointerStart) {
      pointerStart = [event.clientX, event.clientY];
      moved = false;
    }
  }, capture);
  canvas.addEventListener("pointermove", (event) => {
    if (pointerStart && Math.hypot(event.clientX - pointerStart[0], event.clientY - pointerStart[1]) > 3) moved = true;
  }, capture);
  canvas.addEventListener("wheel", (event) => {
    if (pointerStart || !bindings.interactive()) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, { ...capture, passive: false });
  function finishGesture() {
    if (!gesturing) return;
    gesturing = false;
    bindings.gesture(false);
    if (changed) { moved = true; bindings.act({ type: "SET_CAMERA", camera: pose() }); }
  }
  function bindOrbit() {
    const orbit = new OrbitControls(camera, canvas);
    orbit.enableDamping = false;
    orbit.addEventListener("start", () => {
      // OrbitControls starts again when the touch count changes, without ending the gesture.
      if (gesturing) return;
      gesturing = true;
      changed = false;
      bindings.gesture(true);
    });
    orbit.addEventListener("change", () => { if (gesturing) changed = true; draw(); });
    orbit.addEventListener("end", () => {
      if (pointerStart) {
        pointerStart = null;
        finishGesture();
      } else {
        // Each wheel tick emits its own end; keep the capture lock between ticks.
        clearTimeout(wheelTimer);
        wheelTimer = window.setTimeout(finishGesture, 90);
      }
    });
    return orbit;
  }
  controls = bindOrbit();

  const ray = new THREE.Raycaster();
  const cameraPoint = new THREE.Vector3();
  canvas.addEventListener("click", (event) => {
    if (gesturing || moved || !bindings.interactive()) return;
    const rect = canvas.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2(2 * (event.clientX - rect.left) / rect.width - 1,
      1 - 2 * (event.clientY - rect.top) / rect.height), camera);
    const hits = ray.intersectObjects(meshes.filter((mesh) => mesh.visible), false).filter(({ point }) => {
      const depth = -cameraPoint.copy(point).applyMatrix4(camera.matrixWorldInverse).z;
      return depth >= camera.near && depth <= camera.far;
    });
    // The translucent enclosing surface should still allow picking visible targets through it.
    const hit = hits.find((item) => item.object.name !== "body") ?? hits[0];
    if (!hit) return;
    const lps_mm = imaging.toLps(hit.point.toArray() as Point3);
    if (imaging.contains(lps_mm)) bindings.act({ type: "SELECT_POINT", lps_mm });
  }, { signal: lifetime });
  canvas.addEventListener("webglcontextlost", (event) => {
    event.preventDefault();
    bindings.fail("The 3D graphics context was lost.");
  }, { signal: lifetime });

  function display(view: CaseView) {
    const saved = view.camera;
    const up = new THREE.Vector3(...saved.up);
    if (!camera.up.equals(up)) {
      // OrbitControls computes its orbit axis when it is constructed.
      controls.dispose();
      camera.up.copy(up).normalize();
      controls = bindOrbit();
      camera.up.copy(up);
    }
    camera.position.fromArray(saved.position);
    controls.target.fromArray(saved.target);
    camera.fov = saved.fov_deg;
    camera.zoom = saved.zoom;
    camera.updateProjectionMatrix();
    for (const mesh of meshes) mesh.visible = saved.visible_mesh_ids.includes(mesh.name);
    selected = view.marker ? new THREE.Vector3(...imaging.toScene(view.marker.lps_mm)) : null;
    controls.update();
    camera.position.fromArray(saved.position);
    camera.lookAt(controls.target);
    draw();
    if (renderer.getContext().isContextLost()) throw new Error("The 3D graphics context was lost.");
  }
  return {
    display,
    fitOpeningCamera,
    dispose() {
      clearTimeout(wheelTimer);
      observer.disconnect();
      controls.dispose();
      for (const mesh of meshes) { mesh.geometry.dispose(); mesh.material.dispose(); }
      renderer.dispose();
      renderer.forceContextLoss();
      canvas.remove();
    },
  };
}
