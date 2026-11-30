import type { Camera, CaseView, Marker, Point3 } from "./types";

const caseSlugs = ["kidney", "liver", "chest", "demo-001"] as const;
export type CaseSlug = typeof caseSlugs[number];

function caseSlug(value: string | undefined): CaseSlug {
  const slug = caseSlugs.find((item) => item === value);
  if (!slug) throw new Error("This case URL is not supported.");
  return slug;
}

interface Slice {
  sop_instance_uid: string;
  image_position_lps_mm: Point3;
  url: string;
}

export interface Manifest {
  case_id: CaseSlug;
  title?: string;
  source?: { collection: string; case_id: string; url: string; license: string; attribution: string };
  asset_revision: string;
  study_uid: string;
  series_uid: string;
  frame_of_reference_uid: string;
  scene_origin_lps_mm: Point3;
  image_orientation_patient: [number, number, number, number, number, number];
  rows: number;
  columns: number;
  pixel_spacing_mm: [number, number];
  slices: Slice[];
  landmarks: (Marker & { label: string; aliases?: string[] })[];
  meshes: { id: string; url: string; color?: string; opacity?: number }[];
  window_presets: { id: string; label: string; voi: CaseView["ct_voi"] }[];
}

function dot(a: Point3, b: Point3) {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function subtract(a: Point3, b: Point3): Point3 {
  return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}

export function cameraAzimuth({ position, target }: Camera) {
  return Math.round(Math.atan2(position[0] - target[0], position[2] - target[2]) * 180 / Math.PI);
}

export class ImagingCase {
  readonly slices: Slice[];
  readonly sliceIds: string[];
  readonly normal: Point3;
  private readonly r: Point3;
  private readonly c: Point3;

  constructor(readonly manifest: Manifest, readonly url: string) {
    const [rx, ry, rz, cx, cy, cz] = manifest.image_orientation_patient;
    this.r = [rx, ry, rz];
    this.c = [cx, cy, cz];
    this.normal = [ry * cz - rz * cy, rz * cx - rx * cz, rx * cy - ry * cx];
    this.slices = [...manifest.slices].sort((a, b) =>
      dot(subtract(a.image_position_lps_mm, b.image_position_lps_mm), this.normal));
    this.sliceIds = this.slices.map((slice) => slice.sop_instance_uid);
  }

  assetUrl(path: string) {
    // An open manifest must never follow a mutable slice or mesh URL after a deployment.
    if (!/^(?:\.\/)?assets\/[0-9a-f]{64}\/(?:slices\/[\w-]+\.dcm|meshes\/[\w-]+\.json)$/.test(path)) {
      throw new Error("The imaging manifest contains an asset URL that is not content-addressed.");
    }
    return new URL(path, this.url).href;
  }

  windowPreset({ lower, upper }: CaseView["ct_voi"]) {
    return this.manifest.window_presets.find(({ voi }) => voi.lower === lower && voi.upper === upper);
  }

  contains(point: Point3) {
    const first = this.slices[0].image_position_lps_mm;
    const last = this.slices[this.slices.length - 1].image_position_lps_mm;
    const delta = subtract(point, first);
    const [rowSpacing, columnSpacing] = this.manifest.pixel_spacing_mm;
    const col = dot(delta, this.r) / columnSpacing;
    const row = dot(delta, this.c) / rowSpacing;
    const along = dot(delta, this.normal);
    return col >= -0.5 && col <= this.manifest.columns - 0.5 &&
      row >= -0.5 && row <= this.manifest.rows - 0.5 &&
      along >= -1e-6 && along <= dot(subtract(last, first), this.normal) + 1e-6;
  }

  nearest(point: Point3) {
    const distance = (slice: Slice) =>
      Math.abs(dot(subtract(point, slice.image_position_lps_mm), this.normal));
    // Physical plane order and strict comparison give ties to the earlier slice.
    return this.slices.reduce((best, slice) => distance(slice) < distance(best) ? slice : best);
  }

  project(point: Point3, slice: Slice): Point3 {
    const d = dot(subtract(point, slice.image_position_lps_mm), this.normal);
    return [point[0] - d * this.normal[0], point[1] - d * this.normal[1], point[2] - d * this.normal[2]];
  }

  toScene(point: Point3): Point3 {
    const [x, y, z] = subtract(point, this.manifest.scene_origin_lps_mm);
    return [x, z, -y];
  }

  toLps([x, y, z]: Point3): Point3 {
    const [ox, oy, oz] = this.manifest.scene_origin_lps_mm;
    return [x + ox, oy - z, y + oz];
  }

  focus(view: CaseView, marker: Marker): CaseView {
    const target = this.toScene(marker.lps_mm);
    const [x, y, z] = subtract(view.camera.position, view.camera.target);
    return {
      ...view, sop_instance_uid: this.nearest(marker.lps_mm).sop_instance_uid, marker,
      camera: { ...view.camera, target, position: [target[0] + x, target[1] + y, target[2] + z] },
    };
  }

  private openingSlice() {
    const primary = this.manifest.landmarks[0];
    if (this.manifest.source && primary) return this.nearest(primary.lps_mm).sop_instance_uid;
    // The phantom starts inside the stack, away from its named fiducials.
    const fiducials = new Set(this.manifest.landmarks.map((p) => this.nearest(p.lps_mm).sop_instance_uid));
    const quarter = Math.floor(this.slices.length / 4);
    const interior = this.sliceIds.slice(quarter, this.sliceIds.length - quarter).filter((id) => !fiducials.has(id));
    const choices = interior.length ? interior : this.sliceIds;
    return choices[Math.floor(Math.random() * choices.length)];
  }

  initialView(): CaseView {
    return {
      case_id: this.manifest.case_id,
      asset_revision: this.manifest.asset_revision,
      sop_instance_uid: this.openingSlice(),
      ct_voi: this.manifest.window_presets[0].voi,
      marker: null,
      camera: {
        position: [0, 0, 250], target: [0, 0, 0], up: [0, 1, 0], fov_deg: 45, zoom: 1,
        visible_mesh_ids: this.manifest.meshes.map((mesh) => mesh.id),
      },
    };
  }
}

export async function loadCase(page = new URL(window.location.href)): Promise<ImagingCase> {
  const values = page.searchParams.getAll("case");
  if (values.length > 1) throw new Error("This URL specifies more than one case.");
  const slug = caseSlug(values.length ? values[0] : "kidney");
  const url = new URL(`${import.meta.env.BASE_URL}cases/${slug}/manifest.json`, page);
  const response = await fetch(url, { cache: "no-cache" });
  if (!response.ok) throw new Error(`Could not open the imaging manifest (HTTP ${response.status}).`);
  const manifest: Manifest = await response.json();
  if (manifest?.case_id !== slug) throw new Error("The imaging manifest does not match the requested case.");
  return new ImagingCase(manifest, url.href);
}
