import type { ImagingCase, Manifest } from "../fixture";

const targetColors = ["#eeab66", "#89acf2", "#7dcab6", "#d5a5c9"];

export function surfaceAppearance(manifest: Manifest, id: string) {
  const mesh = manifest.meshes.find((item) => item.id === id);
  const index = manifest.landmarks.findIndex((item) => item.id === id);
  const fallbackColor = index < 0 ? "#7dcab6" : targetColors[index % targetColors.length];
  // Only the original, unstyled fixture needs an implicit translucent shell.
  const fallbackOpacity = manifest.case_id === "demo-001" && id === "body" ? 0.22 : 1;
  const color = mesh?.color;
  const opacity = mesh?.opacity;
  return {
    color: typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color) ? color : fallbackColor,
    opacity: typeof opacity === "number" && opacity >= 0 && opacity <= 1 ? opacity : fallbackOpacity,
    label: manifest.landmarks[index]?.label ?? id.replace(/[-_]+/g, " "),
  };
}

export function stackOrientation({ manifest, normal }: ImagingCase) {
  // StackViewport displays increasing column/row indices toward the right/bottom.
  const row = manifest.image_orientation_patient.slice(0, 3);
  const column = manifest.image_orientation_patient.slice(3);
  const directions = [["R", "L"], ["A", "P"], ["I", "S"]];
  const edge = (vector: number[], sign: number) => vector.map((cosine, axis) => ({
    magnitude: Math.abs(cosine), letter: directions[axis][cosine * sign > 0 ? 1 : 0],
  })).filter(({ magnitude }) => magnitude > 0.1).sort((a, b) => b.magnitude - a.magnitude)
    .map(({ letter }) => letter).join("");
  const axis = normal.findIndex((cosine) => Math.abs(cosine) > 0.999);
  return { plane: ["Sagittal", "Coronal", "Axial"][axis] ?? "Oblique",
    left: edge(row, -1), right: edge(row, 1), top: edge(column, -1), bottom: edge(column, 1) };
}
