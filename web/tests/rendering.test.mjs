import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as THREE from "three";
import { createServer } from "vite";

const vite = await createServer({ configFile: false, cacheDir: "node_modules/.vite-rendering-tests",
  optimizeDeps: { noDiscovery: true }, server: { middlewareMode: true, ws: false } });
after(() => vite.close());
const { surfaceAppearance, stackOrientation } = await vite.ssrLoadModule("/src/viewers/presentation.ts");
const { pickSurface } = await vite.ssrLoadModule("/src/viewers/meshScene.ts");

test("pick selects through translucent anatomy, stops at opaque foreground and excludes clipped surfaces", () => {
  const camera = new THREE.PerspectiveCamera(45, 1, 1, 20);
  const ray = new THREE.Raycaster();
  ray.setFromCamera(new THREE.Vector2(0.1, 0), camera);
  function surface(depth, opacity) {
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(15, 15), new THREE.MeshPhongMaterial({ opacity }));
    mesh.position.z = -depth;
    mesh.updateMatrixWorld();
    return mesh;
  }
  const shell = surface(2, 0.22), kidney = surface(5, 0.55), mass = surface(7, 1);
  const surfaces = [surface(21, 1), surface(0.5, 1), mass, kidney, shell];
  const hit = () => pickSurface(ray, camera, surfaces)?.object;
  assert.equal(hit(), mass);
  shell.material.opacity = 1;
  assert.equal(hit(), shell);
  shell.material.opacity = 0.22;
  mass.visible = false;
  assert.equal(hit(), kidney);
  kidney.material.opacity = 0.22;
  assert.equal(hit(), shell, "equally translucent surfaces pick nearest first");
  kidney.material.opacity = shell.material.opacity = 0;
  assert.equal(hit(), undefined);
});

test("a clinical body mesh honors its own material; only the legacy shell defaults to translucent", () => {
  const mesh = { id: "body", url: "body.json" };
  const manifest = { case_id: "kidney", landmarks: [], meshes: [mesh] };
  const appearance = () => surfaceAppearance(manifest, "body");
  assert.equal(appearance().opacity, 1);
  manifest.case_id = "demo-001";
  assert.equal(appearance().opacity, 0.22);
  Object.assign(mesh, { color: "#Ab72CD", opacity: 0 });
  assert.deepEqual(appearance(), { color: "#Ab72CD", opacity: 0, label: "body" });
  Object.assign(mesh, { color: "url(https://example.invalid)", opacity: -0.5 });
  assert.match(appearance().color, /^#[0-9a-f]{6}$/i);
  assert.equal(appearance().opacity, 0.22);
});

test("slice orientation labels follow patient direction even when the image axes are flipped", () => {
  const orientation = (iop, normal) => stackOrientation({ manifest: { image_orientation_patient: iop }, normal });
  assert.deepEqual(orientation([1, 0, 0, 0, 1, 0], [0, 0, 1]),
    { plane: "Axial", left: "R", right: "L", top: "A", bottom: "P" });
  assert.deepEqual(orientation([0, -1, 0, 0, 0, -1], [1, 0, 0]),
    { plane: "Sagittal", left: "P", right: "A", top: "S", bottom: "I" });
});
