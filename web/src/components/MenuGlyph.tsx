/**
 * The menu button's glyph: three bars that fold into an X.
 *
 * Both states are the same three bars, so the change is a transform on one
 * glyph instead of a swap between two icons. The beta header renders it; every
 * other header keeps the plain icon.
 */
export function MenuGlyph({ open }: { open: boolean }) {
  return (
    <span className={`menu-glyph${open ? " is-open" : ""}`} aria-hidden="true">
      <span />
      <span />
      <span />
    </span>
  );
}
