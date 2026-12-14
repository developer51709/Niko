import { type CSSProperties, useEffect, useState } from "react";
import { getSiteAppearance, saveSiteAppearance } from "../../api";
import {
  APPEARANCE_MODES,
  APPEARANCE_SCHEMES,
  DEFAULT_APPEARANCE,
  appearanceSettings,
  appearanceVars,
  applyAppearance,
  type AppearanceSettings,
} from "../../appearance";
import { ColorPicker } from "../dashboard/ColorPicker";
import { Icon } from "../Icon";
import { notifyError, notifySuccess } from "../../utils/toast";

/** Quick starts: the palette the portfolio's README cards ship with. */
const SWATCHES = ["#4f7cff", "#ff5ca8", "#8b5cf6", "#22c55e", "#f59e0b", "#ef4444", "#06b6d4", "#a3a3a3"];

/**
 * The owner's site appearance page.
 *
 * It edits the same three choices the portfolio's palette page makes — seed
 * colour, Material 3 scheme and light or dark mode — and shows them on a card
 * that wears the site's own tokens. Saving writes the document, then paints it,
 * so the beta interface follows at once.
 */
export function AppearanceView({ csrfToken }: { csrfToken?: string }) {
  const [settings, setSettings] = useState<AppearanceSettings>(DEFAULT_APPEARANCE);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const current = appearanceSettings(settings);
  // Scoped variables: the card recolours, the console stays as it is until the
  // owner saves.
  const previewStyle = appearanceVars(current) as CSSProperties;

  useEffect(() => {
    let cancelled = false;
    void getSiteAppearance()
      .then((response) => {
        if (!cancelled) setSettings(appearanceSettings(response.appearance));
      })
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const save = () => {
    setSaving(true);
    void saveSiteAppearance(current, csrfToken)
      .then((response) => {
        const saved = appearanceSettings(response.appearance);
        setSettings(saved);
        applyAppearance(saved);
        notifySuccess("Site appearance saved.", "site-appearance");
      })
      .catch((error: unknown) => {
        notifyError(error instanceof Error ? error.message : "Could not save the site appearance.", "site-appearance");
      })
      .finally(() => setSaving(false));
  };

  return (
    <div className="staff-appearance">
      <header className="staff-guilds-heading">
        <div>
          <span className="panel-kicker">Website</span>
          <h2>Site appearance</h2>
          <p>One seed colour grows into every surface and accent. Members with beta on see this palette; everyone else keeps the shipped colours.</p>
        </div>
      </header>

      <div className="staff-layout">
        <section className="staff-panel">
          <div className="staff-panel-heading">
            <div>
              <span className="panel-kicker">Palette</span>
              <h3>Seed and style</h3>
              <p>An empty seed keeps the site's blue.</p>
            </div>
            <span className="staff-step">01</span>
          </div>

          <div className="staff-fields">
            <div className="form-field">
              <span className="form-label">Seed colour</span>
              <div className="appearance-seed-row">
                <ColorPicker
                  label="seed colour"
                  value={current.seed}
                  swatches={SWATCHES}
                  onChange={(seed) => setSettings({ ...current, seed })}
                  disabled={loading}
                />
                <span className="appearance-seed-value">{current.seed.toUpperCase()}</span>
                {current.seed !== DEFAULT_APPEARANCE.seed && (
                  <button
                    type="button"
                    className="button button-quiet button-small"
                    onClick={() => setSettings({ ...current, seed: DEFAULT_APPEARANCE.seed })}
                  >
                    Use the default
                  </button>
                )}
              </div>
              <div className="appearance-swatches" role="group" aria-label="Seed colour quick starts">
                {SWATCHES.map((swatch) => (
                  <button
                    key={swatch}
                    type="button"
                    aria-label={`Use ${swatch}`}
                    aria-pressed={current.seed === swatch.toLowerCase()}
                    className={current.seed === swatch.toLowerCase() ? "is-active" : ""}
                    style={{ background: swatch }}
                    onClick={() => setSettings({ ...current, seed: swatch.toLowerCase() })}
                  />
                ))}
              </div>
            </div>

            <div className="form-field">
              <span className="form-label">Palette style</span>
              <div className="appearance-schemes" role="group" aria-label="Palette style">
                {APPEARANCE_SCHEMES.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    aria-pressed={current.scheme === option.value}
                    className={current.scheme === option.value ? "is-active" : ""}
                    onClick={() => setSettings({ ...current, scheme: option.value })}
                  >
                    {option.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="form-field">
              <span className="form-label">Mode</span>
              <div className="appearance-schemes" role="group" aria-label="Mode">
                {APPEARANCE_MODES.map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    aria-pressed={current.mode === option.value}
                    className={current.mode === option.value ? "is-active" : ""}
                    onClick={() => setSettings({ ...current, mode: option.value })}
                  >
                    {option.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="staff-panel-footer">
            <span>This palette applies to the beta interface only.</span>
            <button type="button" className="button button-primary" onClick={save} disabled={saving || loading}>
              <Icon name="check" />
              {saving ? "Saving…" : "Save appearance"}
            </button>
          </div>
        </section>

        <section className="staff-panel">
          <div className="staff-panel-heading">
            <div>
              <span className="panel-kicker">Live preview</span>
              <h3>How the palette reads</h3>
              <p>The card uses the site's own tokens, not swatches.</p>
            </div>
            <span className="staff-step">02</span>
          </div>
          <div className="appearance-preview" style={previewStyle}>
            <div className="appearance-preview-bar">
              <strong>Niko dashboard</strong>
              <small>Surface · line · ink</small>
            </div>
            <div className="appearance-preview-row">
              <span className="is-active">Active tab</span>
              <span>Settings</span>
              <span>Activity</span>
            </div>
            <div className="appearance-preview-row">
              <span>Muted text</span>
              <span>Quiet chip</span>
            </div>
            <button type="button" className="appearance-preview-button">Accent button</button>
          </div>
        </section>
      </div>
    </div>
  );
}
