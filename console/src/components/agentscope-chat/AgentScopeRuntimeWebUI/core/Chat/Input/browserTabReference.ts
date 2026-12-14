export interface BrowserTabReference {
  tabId: number;
  title: string;
  url: string;
  sourceUrl: string;
}

export interface BrowserPageReadResult {
  tabId: number;
  title: string;
  sourceUrl: string;
  status: "success" | "empty" | "failed" | "unsupported" | "timeout";
  warnings: string[];
  truncated: boolean;
  body: string;
}

interface ExtensionApi {
  runtime?: {
    sendMessage?: (
      extensionId: string,
      message: unknown,
      callback: (response?: unknown) => void,
    ) => void;
    lastError?: { message?: string };
  };
}

declare global {
  interface Window {
    chrome?: ExtensionApi;
  }
}

const extensionId = import.meta.env.VITE_BROWSER_CONTEXT_EXTENSION_ID || "";
const EXTENSION_REQUEST_TIMEOUT_MS = 35000;

function sendMessage<T>(action: string, payload: Record<string, unknown> = {}) {
  return new Promise<T>((resolve, reject) => {
    const send = window.chrome?.runtime?.sendMessage;
    if (!extensionId || !send) {
      reject(new Error("Browser tab extension is unavailable."));
      return;
    }
    const timeout = window.setTimeout(
      () => reject(new Error("Browser tab extension request timed out.")),
      EXTENSION_REQUEST_TIMEOUT_MS,
    );
    send(extensionId, { version: 1, action, ...payload }, (response) => {
      window.clearTimeout(timeout);
      const error = window.chrome?.runtime?.lastError;
      if (error) {
        reject(new Error(error.message || "Browser tab extension request failed."));
        return;
      }
      if (!response || typeof response !== "object" || (response as { version?: unknown }).version !== 1) {
        reject(new Error("Browser tab extension returned an invalid response."));
        return;
      }
      if ((response as { error?: unknown }).error) {
        reject(new Error(String((response as { error: unknown }).error)));
        return;
      }
      resolve(response as T);
    });
  });
}

export async function listBrowserTabs(): Promise<BrowserTabReference[]> {
  const response = await sendMessage<{ tabs: BrowserTabReference[] }>("browser.tabs.list");
  if (!Array.isArray(response.tabs)) {
    throw new Error("Browser tab extension returned an invalid tab list.");
  }
  return response.tabs.filter((tab) => {
    if (!tab || !Number.isInteger(tab.tabId) || typeof tab.title !== "string" || typeof tab.url !== "string" || typeof tab.sourceUrl !== "string") {
      return false;
    }
    try {
      const url = new URL(tab.url);
      return ["http:", "https:"].includes(url.protocol) && tab.sourceUrl === `${url.origin}${url.pathname}`;
    } catch {
      return false;
    }
  });
}

async function readOne(reference: BrowserTabReference): Promise<BrowserPageReadResult> {
  try {
    const response = await sendMessage<{ result: BrowserPageReadResult }>("browser.page.read", { reference });
    const result = response.result;
    if (
      !result ||
      result.tabId !== reference.tabId ||
      typeof result.title !== "string" ||
      typeof result.sourceUrl !== "string" ||
      !["success", "empty", "failed", "unsupported", "timeout"].includes(result.status) ||
      !Array.isArray(result.warnings) ||
      result.warnings.some((warning) => typeof warning !== "string") ||
      typeof result.truncated !== "boolean" ||
      typeof result.body !== "string" ||
      result.body.length > 100000 ||
      (result.sourceUrl !== "" && !isSanitizedSourceUrl(result.sourceUrl))
    ) {
      throw new Error("Browser tab extension returned an invalid page result.");
    }
    return result;
  } catch (error) {
    return {
      tabId: reference.tabId,
      title: reference.title,
      sourceUrl: reference.sourceUrl,
      status: "failed",
      warnings: [error instanceof Error ? error.message : "Browser page read failed."],
      truncated: false,
      body: "",
    };
  }
}

function isSanitizedSourceUrl(sourceUrl: string) {
  try {
    const url = new URL(sourceUrl);
    return (
      ["http:", "https:"].includes(url.protocol) &&
      sourceUrl === `${url.origin}${url.pathname}`
    );
  } catch {
    return false;
  }
}

export async function readBrowserTabs(references: BrowserTabReference[]) {
  const results: BrowserPageReadResult[] = new Array(references.length);
  let nextIndex = 0;
  const workers = Array.from({ length: Math.min(3, references.length) }, async () => {
    while (nextIndex < references.length) {
      const index = nextIndex++;
      results[index] = await readOne(references[index]);
    }
  });
  await Promise.all(workers);
  return results;
}
