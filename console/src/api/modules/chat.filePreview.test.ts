import { describe, expect, it, vi } from "vitest";
import { getChatFilePreviewRequestUrl } from "./chat";

vi.mock("../config", () => ({
  getApiUrl: (path: string) =>
    `https://console.example.test/gateway/api${path}`,
}));

describe("getChatFilePreviewRequestUrl", () => {
  const endpoint = "https://console.example.test/gateway/api/files/preview";

  it("selects the configured API preview and uses headers in place of the URL token", () => {
    const url = `${endpoint}/workspace/media/image.png`;
    expect(getChatFilePreviewRequestUrl(`${url}?token=legacy`)).toBe(url);
  });

  it.each([
    "https://other.example.test/gateway/api/files/preview/image.png",
    "https://console.example.test/gateway/api/files/preview-other/image.png",
    "blob:https://console.example.test/preview",
    "data:image/png;base64,AAAA",
  ])("does not select %s for authenticated fetch", (url) => {
    expect(getChatFilePreviewRequestUrl(url)).toBeUndefined();
  });
});
