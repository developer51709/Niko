# TODO: Beta CSS loader redesign

This is a future plan. Do not implement it until the current beta UI is ready to move to the public site.

## Why

The beta UI is currently hard to migrate because its CSS is grouped by visual layer instead of matching the base CSS files:

- `beta-flat.css` contains global resets and overrides for many pages.
- `beta-cards.css`, `beta-popups.css`, `beta-appearance.css`, and `beta-font.css` also cover many components.
- All beta files load for every visitor from `web/src/main.tsx`.
- `html[data-beta="on"]` limits where those files apply.

The base CSS loads in two ways: `web/src/styles.css` imports most page sheets with `@import`, and `web/src/main.tsx` imports the component sheets directly. Moving the beta rules into the matching public files would mean untangling a large mixed file and risking cascade changes.

## Goal

Use one optional beta file for each base CSS file. Add a `beta-` prefix to the base file name:

- `styles.css` -> `beta-styles.css`
- `home.css` -> `beta-home.css`
- `bot-analytics.css` -> `beta-bot-analytics.css`
- `guild-settings.css` -> `beta-guild-settings.css`
- `broadcast-studio.css` -> `beta-broadcast-studio.css`

A base file only gets a beta file when it needs beta overrides. The website loads a beta file only when that file exists and beta mode is active for the current user.

This makes future beta updates local to the file they change. When the beta UI is ready for everyone, the beta files can be merged into the base files or loaded for all users.

## Implementation plan

1. Split the current beta CSS by the base file that owns each rule.
   - Put global beta tokens, resets, and shared rules in `beta-styles.css`.
   - Put page or component overrides in the matching `beta-<base>.css` file.
   - Keep shared popup and card rules with the file that owns those components, or move a cross-page rule into `beta-styles.css` if it needs to win over every page.
2. Preserve the cascade order.
   - Keep loading all base CSS first, as the site does now.
   - Load beta files after all base CSS, in the same order as their base files.
   - Do not split a shared beta file into separate pieces unless the resulting order keeps the same specificity and overrides.
3. Discover the beta files through Vite instead of importing them in `main.tsx`.
   - Use `import.meta.glob("./styles/beta-*.css", { eager: true, query: "?url", import: "default" })` to get a URL for every beta file.
   - Build a map from base file name to beta URL.
   - Verify that Vite emits each beta file as a separate CSS asset in production and serves it correctly in development.
4. Load and remove the beta files with the beta state.
   - When `betaUiEnabled` is true, append one `<link rel="stylesheet">` for each beta file that exists.
   - Set `data-beta` before the links are added so the beta rules are ready when they arrive.
   - Remove the beta links when beta mode turns off.
   - Keep `html[data-beta="on"]` in the beta selectors for the first pass. It prevents a loaded beta file from applying outside beta mode and lowers the risk of a style flash.
5. Update the comments and docs that list the CSS files.
6. After the loader is stable and beta is public, promote the beta files.
   - Either merge each `beta-<base>.css` into `<base>.css`, or change the loader to load them for every visitor.
   - Remove `html[data-beta="on"]` after the promotion is complete.

## Notes and risks

- Runtime loading adds a small delay before beta styles apply. A beta visitor may see a brief flash of the public styles while the files load. Keep this in mind for animations and first paint.
- Loading beta files at runtime changes the cascade from a single eagerly imported beta bundle. Check representative pages in light and dark mode after splitting.
- A beta file only needs to exist where there are overrides. Do not create empty beta files for every base file.
- `/auth/status` only reports beta access for signed-in users today. A public rollout will also need one clear public switch so logged-out visitors get the public beta UI.
- Test both the Vite dev server and a production build. The `import.meta.glob` URL behavior has not been tested in this project yet.
