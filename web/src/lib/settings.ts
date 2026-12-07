/** Console settings that survive a reload.
 *
 * Two keys, on purpose. Everything that is not a secret lives under SETTINGS_KEY
 * and is always saved. The API key lives under its own KEY_KEY and is written
 * only when the user ticks "remember on this device"; unticking deletes it. A
 * key the user did not ask to keep never touches storage.
 */
import type { AuthMode, Provider } from "./live";

export const SETTINGS_KEY = "tail-stress.settings.v1";
export const KEY_KEY = "tail-stress.apikey.v1";

export interface Settings {
  provider: Provider;
  model: string;
  region: string;
  projectId: string;
  accountId: string;
  baseUrl: string;
  authMode: AuthMode;
  secretName: string;
  requestFormat: string;
  temperature: number;
  concurrency: number;
  duration: number;
  promptTokens: number;
  outputTokens: number;
  rememberKey: boolean;
}

export const DEFAULTS: Settings = {
  provider: "vertex",
  model: "google/gemma-4-26b-a4b-it-maas",
  region: "global",
  projectId: "",
  accountId: "",
  baseUrl: "",
  authMode: "adc",
  secretName: "",
  requestFormat: "/chat/completions",
  temperature: 0,
  concurrency: 4,
  duration: 30,
  promptTokens: 256,
  outputTokens: 512,
  rememberKey: false,
};

function store(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null; // storage disabled (privacy mode, sandboxed iframe)
  }
}

/** Saved settings merged over the defaults. Unknown or mistyped fields are
 *  dropped rather than trusted, so a stale or hand-edited entry cannot break
 *  the form. */
export function loadSettings(): Settings {
  const raw = store()?.getItem(SETTINGS_KEY);
  if (!raw) return { ...DEFAULTS };
  try {
    const saved = JSON.parse(raw) as Record<string, unknown>;
    const out: Settings = { ...DEFAULTS };
    for (const k of Object.keys(DEFAULTS) as (keyof Settings)[]) {
      if (typeof saved[k] === typeof DEFAULTS[k]) (out as any)[k] = saved[k];
    }
    return out;
  } catch {
    return { ...DEFAULTS };
  }
}

export function saveSettings(s: Settings): void {
  try {
    store()?.setItem(SETTINGS_KEY, JSON.stringify(s));
  } catch {
    /* quota or disabled storage: settings just won't persist */
  }
}

export function loadApiKey(): string {
  return store()?.getItem(KEY_KEY) ?? "";
}

export function saveApiKey(key: string): void {
  try {
    if (key) store()?.setItem(KEY_KEY, key);
    else store()?.removeItem(KEY_KEY);
  } catch {
    /* see saveSettings */
  }
}

export function clearApiKey(): void {
  store()?.removeItem(KEY_KEY);
}

export function clearAll(): void {
  store()?.removeItem(SETTINGS_KEY);
  store()?.removeItem(KEY_KEY);
}
