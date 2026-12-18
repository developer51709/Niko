import {
  argbFromHex,
  hexFromArgb,
  Hct,
  SchemeExpressive,
  SchemeFidelity,
  SchemeMonochrome,
  SchemeTonalSpot,
  SchemeVibrant,
} from "@material/material-color-utilities";

/**
 * The site palette, built the same way as the portfolio's.
 *
 * One seed colour and one Material 3 scheme produce every surface, line and
 * accent role, for light or dark. `applyAppearance` writes those roles onto the
 * document's CSS variables, so the whole interface follows the owner's choice
 * with no re-render.
 */
export type AppearanceScheme =
  | "expressive"
  | "tonalSpot"
  | "vibrant"
  | "fidelity"
  | "monochrome";
export type AppearanceMode = "dark" | "light";

export interface AppearanceSettings {
  seed: string;
  scheme: AppearanceScheme;
  mode: AppearanceMode;
}

export const APPEARANCE_SCHEMES: Array<{ value: AppearanceScheme; label: string }> = [
  { value: "expressive", label: "Expressive" },
  { value: "tonalSpot", label: "Tonal spot" },
  { value: "vibrant", label: "Vibrant" },
  { value: "fidelity", label: "Fidelity" },
  { value: "monochrome", label: "Monochrome" },
];

export const APPEARANCE_MODES: Array<{ value: AppearanceMode; label: string }> = [
  { value: "dark", label: "Dark" },
  { value: "light", label: "Light" },
];

/** A calm blue, the same one the site shipped with. */
export const DEFAULT_APPEARANCE: AppearanceSettings = {
  seed: "#4f7cff",
  scheme: "tonalSpot",
  mode: "dark",
};

const SCHEMES = {
  tonalSpot: SchemeTonalSpot,
  vibrant: SchemeVibrant,
  expressive: SchemeExpressive,
  fidelity: SchemeFidelity,
  monochrome: SchemeMonochrome,
};

const HEX = /^#[0-9a-f]{6}$/i;

/** A stored seed can be blank; blank means the default blue. */
export function appearanceSettings(
  value?: Partial<AppearanceSettings> | null,
): AppearanceSettings {
  const seed = value?.seed && HEX.test(value.seed) ? value.seed.toLowerCase() : DEFAULT_APPEARANCE.seed;
  const scheme = APPEARANCE_SCHEMES.some((option) => option.value === value?.scheme)
    ? (value!.scheme as AppearanceScheme)
    : DEFAULT_APPEARANCE.scheme;
  const mode = value?.mode === "light" || value?.mode === "dark" ? value.mode : DEFAULT_APPEARANCE.mode;
  return { seed, scheme, mode };
}

interface Roles {
  primary: string;
  onPrimary: string;
  primaryContainer: string;
  tertiary: string;
  tertiaryContainer: string;
  error: string;
  onError: string;
  errorContainer: string;
  onErrorContainer: string;
  surfaceContainerLowest: string;
  surfaceContainerLow: string;
  surfaceContainer: string;
  surfaceContainerHigh: string;
  onSurface: string;
  onSurfaceVariant: string;
  outline: string;
  outlineVariant: string;
}

const ROLE_NAMES = [
  "primary",
  "onPrimary",
  "primaryContainer",
  "tertiary",
  "tertiaryContainer",
  "error",
  "onError",
  "errorContainer",
  "onErrorContainer",
  "surfaceContainerLowest",
  "surfaceContainerLow",
  "surfaceContainer",
  "surfaceContainerHigh",
  "onSurface",
  "onSurfaceVariant",
  "outline",
  "outlineVariant",
] as const;

const palettes = new Map<string, Roles>();

/** Material 3 roles from one seed, scheme and mode. */
export function appearancePalette(value?: Partial<AppearanceSettings> | null): Roles {
  const { seed, scheme, mode } = appearanceSettings(value);
  const dark = mode === "dark";
  const key = `${seed}:${scheme}:${dark}`;
  const cached = palettes.get(key);
  if (cached) return cached;

  const Scheme = SCHEMES[scheme] ?? SchemeTonalSpot;
  const roles = new Scheme(Hct.fromInt(argbFromHex(seed)), dark, 0) as unknown as Record<string, number>;

  const out = {} as Roles;
  for (const role of ROLE_NAMES) {
    out[role] = roles[role] === undefined ? "#000000" : hexFromArgb(roles[role] ?? 0);
  }
  palettes.set(key, out);
  return out;
}

/** The site's tokens, filled from the palette. Preview and apply both read this. */
export function appearanceVars(value?: Partial<AppearanceSettings> | null): Record<string, string> {
  const settings = appearanceSettings(value);
  const p = appearancePalette(settings);
  const dark = settings.mode === "dark";
  return {
    "--canvas": p.surfaceContainerLowest,
    "--sidebar": dark ? p.surfaceContainerLowest : p.surfaceContainerLow,
    /* Card roles, named as the portfolio names them, so the beta card sheet
       does not depend on a page's own local token overrides. */
    "--card": p.surfaceContainerLow,
    "--card-muted": p.surfaceContainer,
    "--card-raised": p.surfaceContainerHigh,
    "--surface": p.surfaceContainerLow,
    "--surface-muted": p.surfaceContainer,
    "--surface-raised": p.surfaceContainerHigh,
    "--callout": p.surfaceContainerLow,
    "--nav-active": p.surfaceContainerHigh,
    "--ink": p.onSurface,
    "--muted": p.onSurfaceVariant,
    "--dim": p.outline,
    "--line": p.outlineVariant,
    "--line-soft": p.outlineVariant,
    "--accent": p.primary,
    "--accent-dark": p.primary,
    "--sage": p.tertiary,
    "--filter-active": `color-mix(in srgb, ${p.primary} 16%, ${p.surfaceContainerLow})`,
    "--filter-border": p.outlineVariant,
    "--toggle-off": p.outline,
    "--dot": p.outline,
    /* Stable beta roles: a page or layout that declares its own legacy token
       names cannot replace these, so the flat beta sheets always find the
       owner's palette. */
    "--theme-canvas": p.surfaceContainerLowest,
    "--theme-sidebar": dark ? p.surfaceContainerLowest : p.surfaceContainerLow,
    "--theme-card": p.surfaceContainerLow,
    "--theme-card-muted": p.surfaceContainer,
    "--theme-card-raised": p.surfaceContainerHigh,
    "--theme-field": p.surfaceContainer,
    "--theme-ink": p.onSurface,
    "--theme-on-primary": p.onPrimary,
    "--theme-muted": p.onSurfaceVariant,
    "--theme-dim": p.outline,
    "--theme-line": p.outlineVariant,
    "--theme-accent": p.primary,
    "--theme-sage": p.tertiary,
    "--theme-callout": p.surfaceContainerLow,
    "--theme-nav-active": p.surfaceContainerHigh,
    "--theme-error": p.error,
    "--theme-on-error": p.onError,
    "--theme-error-container": p.errorContainer,
    "--theme-on-error-container": p.onErrorContainer,
  };
}

/** Write the palette onto the document, so every token-driven rule follows. */
export function applyAppearance(value?: Partial<AppearanceSettings> | null): AppearanceSettings {
  const settings = appearanceSettings(value);
  const root = document.documentElement;
  const vars = appearanceVars(settings);
  for (const [name, color] of Object.entries(vars)) {
    root.style.setProperty(name, color);
  }
  root.style.colorScheme = settings.mode;
  root.dataset.appearance = settings.mode;
  document.querySelectorAll('meta[name="theme-color"]').forEach((meta) => {
    meta.setAttribute("content", vars["--theme-canvas"]);
  });
  return settings;
}

/**
 * The owner's saved palette. A missing or unreachable answer keeps the shipped
 * colours, so a slow API never leaves the interface unstyled.
 */
export async function loadSiteAppearance(): Promise<AppearanceSettings> {
  try {
    const response = await fetch("/api/site/appearance", { headers: { Accept: "application/json" } });
    if (!response.ok) return appearanceSettings(null);
    const body = (await response.json()) as { appearance?: Partial<AppearanceSettings> };
    return appearanceSettings(body?.appearance);
  } catch {
    return appearanceSettings(null);
  }
}
