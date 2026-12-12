import { req } from "./api";

export interface Tool { id: string; name: string; description: string; enabled: boolean; parameters: Record<string, any> }
export interface Recipe {
  id: string; name: string; description: string; version: 1; enabled: boolean;
  steps: { tool: string; args: Record<string, unknown> }[];
}
export interface Skill { version: string; id: string; name: string; description: string; instructions: string; enabled: boolean }
export interface DeskInfo {
  skills: Skill[];
  model: string | null; provider: string | null; base_url: string | null; persistent: boolean;
  tools: Tool[]; recipes: Recipe[];
}
export interface RunSummary {
  skill?: string | null; id: string; prompt: string; mode: "local" | "agent"; workflow: string;
  state: "queued" | "running" | "completed" | "cancelled" | "failed" | "interrupted";
  created_at: number; updated_at: number; parent_id: string | null;
  files: string[]; model: string | null;
}
export interface Run extends RunSummary {
  events: { time: number; message: string; tool?: string; detail?: string }[];
  outputs: {name: string; size: number}[];
  answer: string; error: string;
}
export interface RunInput {
  prompt: string; mode: "local" | "agent"; workflow: string;
  skill?: string; skill_version?: string; files: File[]; parent_id?: string | null; expected_endpoint?: string | null;
}
const endpoint = "/v1/workbench";
const post = (path: string, data: unknown) => req(endpoint+path, { method: "POST", body: JSON.stringify(data) });
const encode = async (file: File) => {
  if (file.size > 8 * 1024 * 1024) throw new Error("单个文件不能超过 8 MB");
  const bytes = new Uint8Array(await file.arrayBuffer());
  let raw = "";
  for (let i=0; i<bytes.length; i+=16384) raw += String.fromCharCode(...bytes.subarray(i, i+16384));
  return { name: file.name, data: btoa(raw) };
};
export const desk = {
  info: (): Promise<DeskInfo> => req(endpoint+"/info"),
  list: (): Promise<RunSummary[]> => req(endpoint+"/runs"),
  run: async (input: RunInput): Promise<Run> => {
    if(input.files.reduce((total, f)=>total+f.size,0) > 12*1024*1024) throw new Error("附件总大小不能超过 12 MB");
    return post("/runs", {...input, files: await Promise.all(input.files.map(encode))});
  },
  get: (id: string): Promise<Run> => req(endpoint+"/runs/"+id),
  cancel: (id: string): Promise<Run> => post("/runs/"+id+"/cancel", {}),
  forget: (id: string): Promise<void> => post("/runs/"+id+"/forget", {}),
  artifact: (id: string, name: string): Promise<{name: string; content: string}> => post("/runs/"+id+"/artifact", {name}),
  toggle: (id: string, enabled: boolean): Promise<DeskInfo> => post("/toggle",{id,enabled}),
  office: (id: string, name: string): Promise<{name: string; data: string}> => post("/runs/"+id+"/office", {name}),
  previewSkill: (text: string): Promise<Skill> => post("/skills/preview", {text}),
  installSkill: (text: string): Promise<DeskInfo> => post("/skills/install", {text}),
  toggleSkill: (id: string, enabled: boolean): Promise<DeskInfo> => post("/skills/toggle", {id,enabled}),
  uninstallSkill: (id: string): Promise<DeskInfo> => post("/skills/uninstall", {id}),
  install: (recipe: unknown): Promise<DeskInfo> => post("/install", {recipe}),
  uninstall: (id: string): Promise<DeskInfo> => post("/uninstall",{id}),
};
