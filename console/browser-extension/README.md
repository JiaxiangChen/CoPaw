# Swe Browser Tab Reference

This is a manually loaded Chrome Manifest V3 extension for local Console development. It reads only tabs selected in the current chat request.

## Load the extension

1. Open `chrome://extensions` in desktop Chrome and enable **Developer mode**.
2. Select **Load unpacked** and choose this `console/browser-extension` directory.
3. Accept Chrome's HTTP and HTTPS site access prompt. The extension needs site access to read pages selected in Chat.
4. Copy the extension ID shown on the extension card.
5. Set `VITE_BROWSER_CONTEXT_EXTENSION_ID=<extension-id>` in the Console environment, then restart the Vite server.

The first release accepts Console messages from `http://localhost:5173` and `http://127.0.0.1:5173`. If the Console dev server uses a different origin, update `externally_connectable.matches` in `manifest.json` and the matching origin allowlist in `service-worker.js`, reload the extension, and restart Console.

The extension exposes only tab listing, selected-page reading, and a protocol ping. It does not read cookies, browser storage, form values, or editable-field values. Page content is sent to the active chat request and treated as untrusted analysis material.
