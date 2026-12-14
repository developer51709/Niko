import type { CSSProperties } from "react";

/**
 * Discord's display-name style, drawn the way the Discord client draws it.
 *
 * The customization preview passes the profile it is about to save, so the
 * preview and the saved name share one set of rules: the font, then the effect
 * the profile asks for. Effect ids are Discord's own (1 solid, 2 gradient,
 * 3 neon, 4 toon, 5 pop, 6 glow, 7 prism, 8 gummy); an unknown id falls back to
 * the gradient, as it does in Discord.
 *
 * Effects that take one colour get the shades their strokes and highlights
 * need mixed from it here, and the CSS classes only read the `--dns-*` values.
 */
type NameStyle = CSSProperties & Record<`--dns-${string}`, string>;

export interface DiscordNameStyle {
  /** Font and effect classes for the name element. */
  className: string;
  style: NameStyle;
  /** Gummy paints every letter with the next profile colour. */
  letterColors?: string[];
}

export interface DiscordNameSettings {
  name_font_id?: number | null;
  name_effect_id?: number | null;
  name_colors?: number[] | null;
}

/** Discord stores a colour as a packed 0xRRGGBB integer. */
function toHex(value: number): string {
  return `#${Math.max(0, Math.min(0xffffff, Math.trunc(value))).toString(16).padStart(6, "0")}`;
}

/** Mixes `#rrggbb` towards white (positive amount) or black (negative). */
function shade(hex: string, amount: number): string {
  const value = parseInt(hex.slice(1), 16);
  const channel = (shift: number) => {
    const base = (value >> shift) & 0xff;
    const target = amount > 0 ? 255 : 0;
    const mixed = Math.round(base + (target - base) * Math.abs(amount));
    return mixed.toString(16).padStart(2, "0");
  };
  return `#${channel(16)}${channel(8)}${channel(0)}`;
}

export function discordNameStyle(settings: DiscordNameSettings): DiscordNameStyle {
  const font = settings.name_font_id ? `profile-preview-name-font-${settings.name_font_id}` : "";
  const palette = (settings.name_colors ?? [])
    .filter((color) => Number.isInteger(color))
    .map(toHex);
  const main = palette[0];
  if (!main) return { className: font, style: {} };

  const style: NameStyle = {
    "--dns-main": main,
    "--dns-light-1": shade(main, 0.82),
    "--dns-light-2": shade(main, 0.5),
    "--dns-dark-2": shade(main, -0.55),
    "--dns-neon-stroke": shade(main, -0.35),
    "--dns-toon-stroke": shade(main, -0.65),
    "--dns-glow": palette[1] ?? main,
  };
  const withEffect = (name: string, extra: Partial<DiscordNameStyle> = {}): DiscordNameStyle => ({
    className: `${font} ${name}`.trim(),
    style,
    ...extra,
  });

  switch (settings.name_effect_id) {
    case 1:
      return withEffect("discord-name-solid");
    case 3:
      return withEffect("discord-name-neon");
    case 4:
      return withEffect("discord-name-toon");
    case 5:
      return withEffect("discord-name-pop");
    case 6:
      return withEffect("discord-name-glow");
    case 7:
      // The palette twice over, so the scrolling gradient tiles seamlessly.
      style["--dns-stops"] = [...palette, ...palette, main].join(", ");
      return withEffect("discord-name-prism");
    case 8:
      return withEffect("discord-name-gummy", { letterColors: palette });
    default:
      style["--dns-stops"] = palette.join(", ");
      return withEffect("discord-name-gradient");
  }
}
