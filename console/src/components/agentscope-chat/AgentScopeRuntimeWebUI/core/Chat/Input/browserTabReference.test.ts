import { afterEach, describe, expect, it, vi } from "vitest";

describe("browser tab read queue", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
    vi.unstubAllGlobals();
  });

  it("reads every selected tab with no more than three concurrent requests", async () => {
    vi.stubEnv("VITE_BROWSER_CONTEXT_EXTENSION_ID", "test-extension-id");
    let activeReads = 0;
    let maximumActiveReads = 0;
    const sendMessage = vi.fn(
      (_extensionId: string, message: { reference?: { tabId: number } }, callback: (response: unknown) => void) => {
        activeReads += 1;
        maximumActiveReads = Math.max(maximumActiveReads, activeReads);
        window.setTimeout(() => {
          const tabId = message.reference?.tabId ?? 1;
          activeReads -= 1;
          callback({
            version: 1,
            result:
              tabId === 2
                ? { tabId }
                : {
                    tabId,
                    title: `Tab ${tabId}`,
                    sourceUrl: `https://example.com/${tabId}`,
                    status: "success",
                    warnings: [],
                    truncated: false,
                    body: `Page ${tabId}`,
                  },
          });
        }, 0);
      },
    );
    vi.stubGlobal("chrome", { runtime: { sendMessage } });
    const { readBrowserTabs } = await import("./browserTabReference");
    const references = Array.from({ length: 7 }, (_, index) => {
      const tabId = index + 1;
      return {
        tabId,
        title: `Tab ${tabId}`,
        url: `https://example.com/${tabId}?private=value`,
        sourceUrl: `https://example.com/${tabId}`,
      };
    });

    const results = await readBrowserTabs(references);

    expect(results).toHaveLength(references.length);
    expect(results.map((result) => result.tabId)).toEqual(
      references.map((reference) => reference.tabId),
    );
    expect(results[1].status).toBe("failed");
    expect(results[2].status).toBe("success");
    expect(maximumActiveReads).toBe(3);
    expect(sendMessage).toHaveBeenCalledTimes(references.length);
  });
});
