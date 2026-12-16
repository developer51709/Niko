import { useId, useState } from "react";
import { Check, Search } from "lucide-react";
import { useStrings } from "../../i18n";
import { ChannelGlyph } from "./ChannelSelect";

export type ChannelExclusionOption = {
  id: string;
  name: string;
  type?: string;
  nsfw?: boolean;
  rules?: boolean;
  voice?: boolean;
};

/**
 * Searchable grid of channel toggles for settings that exclude channels.
 *
 * The grid keeps many channels compact on desktop and drops to one column on
 * narrow screens, while the search filters by name without changing what is
 * selected.
 */
export function ChannelExclusionsPicker({
  options,
  value,
  onChange,
}: {
  options: ChannelExclusionOption[];
  value: string[];
  onChange: (next: string[]) => void;
}) {
  const { t } = useStrings("dashboard");
  const [query, setQuery] = useState("");
  const idPrefix = useId();
  const labelId = `${idPrefix}-label`;
  const hintId = `${idPrefix}-hint`;
  const listId = `${idPrefix}-list`;
  const needle = query.trim().toLocaleLowerCase();
  const filtered = needle
    ? options.filter((option) => `${option.voice ? "" : "#"}${option.name}`.toLocaleLowerCase().includes(needle))
    : options;
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((selected) => selected !== id) : [...value, id]);

  return <div className="leveling-excluded">
    <div className="leveling-excluded-head">
      <div className="leveling-excluded-copy">
        <span className="form-label" id={labelId}>{t("leveling.excludedLabel")}</span>
        <p id={hintId}>{t("leveling.excludedHint")}</p>
      </div>
      {value.length > 0 && <span className="leveling-excluded-count" aria-live="polite">{t("leveling.excludedCount", { count: value.length })}</span>}
    </div>
    <div className="leveling-excluded-toolbar">
      <div className="leveling-excluded-search">
        <Search size={14} aria-hidden="true" />
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={t("leveling.excludedSearch")}
          aria-label={t("leveling.excludedSearch")}
          aria-controls={listId}
          autoComplete="off"
          spellCheck={false}
        />
      </div>
      {value.length > 0 && <button type="button" className="leveling-excluded-clear" onClick={() => onChange([])}>{t("leveling.excludedClear")}</button>}
    </div>
    {filtered.length === 0
      ? <div className="leveling-excluded-empty">{t("pickers.noResults")}</div>
      : <div className="leveling-excluded-list" id={listId} role="group" aria-labelledby={labelId} aria-describedby={hintId}>
        {filtered.map((option) => {
          const id = String(option.id);
          const selected = value.includes(id);
          return <label className={`leveling-excluded-option${selected ? " is-selected" : ""}`} key={id}>
            <input type="checkbox" checked={selected} onChange={() => toggle(id)} />
            <ChannelGlyph channel={{ id, name: option.name, type: option.voice ? option.type || "voice" : option.type, nsfw: option.nsfw, rules: option.rules }} />
            <span className="leveling-excluded-name">{option.name}</span>
            <span className="leveling-excluded-check" aria-hidden="true">{selected && <Check size={12} strokeWidth={3} />}</span>
          </label>;
        })}
      </div>}
  </div>;
}
