import { cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

describe("useBrowserTabExtension", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllEnvs();
    vi.resetModules();
    vi.unstubAllGlobals();
  });

  it("reports available when the extension can return an empty tab list", async () => {
    vi.stubEnv("VITE_BROWSER_CONTEXT_EXTENSION_ID", "test-extension-id");
    vi.stubGlobal("chrome", {
      runtime: {
        sendMessage: vi.fn(
          (
            _extensionId: string,
            _request: unknown,
            callback: (response: unknown) => void,
          ) => callback({ version: 1, tabs: [] }),
        ),
      },
    });
    const { default: useBrowserTabExtension } = await import(
      "./useBrowserTabExtension"
    );

    const { result } = renderHook(() => useBrowserTabExtension());

    await waitFor(() => expect(result.current.available).toBe(true));
  });

  it("reports unavailable when the extension cannot return tab information", async () => {
    vi.stubEnv("VITE_BROWSER_CONTEXT_EXTENSION_ID", "test-extension-id");
    vi.stubGlobal("chrome", {
      runtime: {
        sendMessage: vi.fn(
          (
            _extensionId: string,
            _request: unknown,
            callback: (response: unknown) => void,
          ) => callback(undefined),
        ),
      },
    });
    const { default: useBrowserTabExtension } = await import(
      "./useBrowserTabExtension"
    );

    const { result } = renderHook(() => useBrowserTabExtension());

    await waitFor(() => expect(result.current.available).toBe(false));
  });
});
