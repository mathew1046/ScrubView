export type Point3 = [number, number, number];

export interface Marker {
  id: string;
  lps_mm: Point3;
}

export interface Camera {
  position: Point3;
  target: Point3;
  up: Point3;
  fov_deg: number;
  zoom: number;
  visible_mesh_ids: string[];
}

export interface CaseView {
  case_id: string;
  asset_revision: string;
  sop_instance_uid: string;
  ct_voi: { lower: number; upper: number };
  marker: Marker | null;
  camera: Camera;
}

export interface Session {
  session_id: string;
  revision: number;
  view: CaseView;
}

export interface MutationContext {
  command_id: string;
  expected_revision: number;
  rendered_revision: number;
}

export interface CommandRequest extends MutationContext {
  transcript: string;
}

export type ViewAction =
  | { type: "SET_SLICE"; sop_instance_uid: string }
  | { type: "SELECT_POINT"; lps_mm: Point3 }
  | { type: "SET_WINDOW"; preset_id: string }
  | { type: "SET_CAMERA"; camera: Camera }
  | { type: "OPEN_REFERENCE"; evidence_id: string };

export interface ActionRequest extends MutationContext {
  action: ViewAction;
}

export interface MutationResult extends Session {
  status: "applied" | "clarify" | "unsupported" | "unavailable" | "conflict";
  message: string;
  evidence_id?: string | null;
  restored_evidence_id?: string | null;
}

export interface ReportEntry {
  evidence_id: string;
  note: string;
  created_at: string;
}

export interface ScrubViewApi {
  createSession(): Promise<Session>;
  getSession(): Promise<Session>;
  sendCommand(request: CommandRequest, sessionId?: string): Promise<MutationResult>;
  sendAction(request: ActionRequest, sessionId?: string): Promise<MutationResult>;
  getReport(sessionId?: string): Promise<{ entries: ReportEntry[] }>;
}
