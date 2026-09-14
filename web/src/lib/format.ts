export const ms = (v: number | null | undefined, digits = 0): string =>
  v == null ? "—" : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v.toFixed(digits)} ms`;

export const num = (v: number | null | undefined, digits = 2): string =>
  v == null ? "—" : v.toFixed(digits);

export const pct = (v: number | null | undefined, digits = 1): string =>
  v == null ? "—" : `${(v * 100).toFixed(digits)}%`;

export const int = (v: number | null | undefined): string =>
  v == null ? "—" : v.toLocaleString();

export const shortDate = (iso: string | null): string =>
  iso ? iso.replace("T", " ").replace("Z", " UTC") : "—";
