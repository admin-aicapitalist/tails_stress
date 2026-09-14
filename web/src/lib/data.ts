import { SCHEMA_VERSION, type RunIndex, type Summary } from "../types";

const base = import.meta.env.BASE_URL;

/** A schema mismatch must be visible, not silently rendered as wrong numbers. */
function checkSchema(got: string, where: string): void {
  const major = (v: string) => v.split("/")[1]?.split(".")[0];
  if (major(got) !== major(SCHEMA_VERSION)) {
    throw new Error(`${where}: schema ${got} is incompatible with ${SCHEMA_VERSION}`);
  }
}

export async function loadIndex(): Promise<RunIndex> {
  const res = await fetch(`${base}runs/index.json`);
  if (!res.ok) throw new Error(`no run index (${res.status}) — run: tail-stress ingest`);
  const index: RunIndex = await res.json();
  checkSchema(index.schema_version, "index.json");
  return index;
}

export async function loadSummary(file: string): Promise<Summary> {
  const res = await fetch(`${base}runs/${file}`);
  if (!res.ok) throw new Error(`cannot load ${file} (${res.status})`);
  const summary: Summary = await res.json();
  checkSchema(summary.schema_version, file);
  return summary;
}
