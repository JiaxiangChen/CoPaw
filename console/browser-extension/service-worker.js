const MAX_PAGE_CHARACTERS = 100000;
const INJECTION_RESULT_GRACE_MS = 1000;

function isLocalConsoleOrigin(origin) {
  return ["http://localhost:5173", "http://127.0.0.1:5173"].includes(origin);
}

function safeUrl(rawUrl) {
  const url = new URL(rawUrl);
  return `${url.origin}${url.pathname}`;
}

function failure(tab, status, warning) {
  let sourceUrl = "";
  try {
    sourceUrl = safeUrl(tab.url || "");
  } catch {
    // Browser-internal pages do not have a web source URL.
  }
  return {
    tabId: tab.id,
    title: tab.title || "",
    sourceUrl,
    status,
    warnings: [warning],
    truncated: false,
    body: "",
  };
}

async function listTabs() {
  const tabs = await chrome.tabs.query({});
  return tabs
    .filter((tab) => tab.id !== undefined && /^https?:\/\//i.test(tab.url || ""))
    .map((tab) => ({
      tabId: tab.id,
      title: tab.title || tab.url,
      url: tab.url,
      sourceUrl: safeUrl(tab.url),
    }));
}

async function extractVisibleDocument(maxCharacters, deadline) {
  const doc = document;
  const originalX = window.scrollX;
  const originalY = window.scrollY;
  const textChunks = [];
  const seenTextNodes = new WeakMap();
  const seenTableRows = new WeakSet();
  let stagnantSteps = 0;
  let previousHeight = -1;
  let truncated = false;
  let timedOut = false;
  let characterCount = 0;

  function isVisible(element) {
    for (let current = element; current && current !== doc.documentElement; current = current.parentElement) {
      if (current.hidden || current.getAttribute("aria-hidden") === "true") return false;
      const style = getComputedStyle(current);
      if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
    }
    const rect = element.getBoundingClientRect();
    return Boolean(rect.width && rect.height);
  }

  function getVisibleText(root) {
    const parts = [];
    const rootTable = root.nodeType === Node.ELEMENT_NODE ? root.closest("table") : null;
    const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    let length = 0;
    while ((node = walker.nextNode())) {
      if (Date.now() >= deadline) {
        timedOut = true;
        break;
      }
      const parent = node.parentElement;
      if (
        !parent ||
        parent.closest("script,style,noscript,template,svg,canvas,iframe,input,textarea,select,option,button,[contenteditable],[hidden],[aria-hidden='true']") ||
        (rootTable && parent.closest("table") !== rootTable) ||
        !isVisible(parent)
      ) continue;
      const value = node.nodeValue.trim();
      if (value) {
        const available = maxCharacters - characterCount - length;
        const separatorLength = parts.length ? 1 : 0;
        if (value.length + separatorLength > available) {
          const partialLength = Math.max(0, available - separatorLength);
          if (partialLength) parts.push(value.slice(0, partialLength));
          truncated = true;
          break;
        }
        parts.push(value);
        length += value.length + separatorLength;
      }
    }
    return parts.join(" ");
  }

  function appendText(value) {
    if (!value) return;
    const separatorLength = textChunks.length ? 1 : 0;
    const available = maxCharacters - characterCount - separatorLength;
    if (value.length > available) {
      if (available > 0) {
        textChunks.push(value.slice(0, available));
        characterCount += available + separatorLength;
      }
      truncated = true;
      return;
    }
    characterCount += value.length + separatorLength;
    textChunks.push(value);
  }

  function collect() {
    const walker = doc.createTreeWalker(doc.body || doc.documentElement, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (Date.now() >= deadline) {
        timedOut = true;
        return;
      }
      const parent = node.parentElement;
      if (!parent || parent.closest("script,style,noscript,template,svg,canvas,iframe,input,textarea,select,option,button,[contenteditable],[hidden],[aria-hidden='true']")) continue;
      if (parent.closest("table")) continue;
      if (!isVisible(parent)) continue;
      const value = node.nodeValue.trim();
      if (value && seenTextNodes.get(node) !== value) {
        seenTextNodes.set(node, value);
        appendText(value);
        if (truncated) return;
      }
    }
    for (const table of doc.querySelectorAll("table")) {
      if (Date.now() >= deadline) {
        timedOut = true;
        return;
      }
      if (!isVisible(table)) continue;
      for (const row of table.rows) {
        if (Date.now() >= deadline) {
          timedOut = true;
          return;
        }
        if (!isVisible(row) || seenTableRows.has(row)) continue;
        const cells = [];
        for (const cell of row.cells) {
          if (Date.now() >= deadline) {
            timedOut = true;
            return;
          }
          if (isVisible(cell)) cells.push(getVisibleText(cell));
          if (timedOut || truncated) break;
        }
        const rowText = cells.join(" | ").trim();
        if (rowText) {
          appendText(rowText);
          seenTableRows.add(row);
        }
        if (truncated) return;
        if (timedOut) return;
      }
    }
  }

  try {
    while (Date.now() < deadline) {
      collect();
      if (truncated || timedOut) break;
      const height = Math.max(doc.documentElement.scrollHeight, doc.body?.scrollHeight || 0);
      const before = window.scrollY;
      window.scrollTo(0, Math.min(before + Math.max(window.innerHeight * 0.8, 400), height));
      const after = window.scrollY;
      const moved = after !== before;
      const grew = height !== previousHeight;
      if (after + window.innerHeight >= height && !moved && !grew) stagnantSteps += 1;
      else stagnantSteps = 0;
      previousHeight = height;
      if (stagnantSteps >= 2) break;
      await new Promise((resolve) => setTimeout(resolve, Math.min(100, deadline - Date.now())));
    }
    if (!truncated && !timedOut && Date.now() < deadline) collect();
  } finally {
    window.scrollTo(originalX, originalY);
  }

  return { title: doc.title, body: textChunks.join("\n"), truncated, timedOut: timedOut || Date.now() >= deadline };
}

async function getTabFrameIds(tabId) {
  const frames = await chrome.scripting.executeScript({
    target: { tabId, allFrames: true },
    func: () => true,
  });
  return frames.map((frame) => frame.frameId);
}

async function awaitBeforeDeadline(operation, deadline) {
  let timer;
  try {
    const expired = new Promise((resolve) => {
      timer = setTimeout(() => resolve({ timedOut: true }), Math.max(0, deadline - Date.now()));
    });
    const result = operation.then((value) => ({ timedOut: false, value }));
    return await Promise.race([result, expired]);
  } finally {
    clearTimeout(timer);
  }
}

async function readTab(reference) {
  if (!reference || !Number.isInteger(reference.tabId) || typeof reference.url !== "string") {
    return failure({}, "failed", "The selected tab reference is invalid.");
  }
  const deadline = Date.now() + 30000;
  const tabLookup = await awaitBeforeDeadline(
    chrome.tabs.get(reference.tabId).catch(() => null),
    deadline,
  );
  if (tabLookup.timedOut) return failure(reference, "timeout", "The page read reached its 30 second deadline.");
  const tab = tabLookup.value;
  if (!tab) return failure(reference, "failed", "The selected tab is closed.");
  if (tab.url !== reference.url) return failure(tab, "failed", "The selected tab has navigated since it was chosen.");
  if (!/^https?:\/\//i.test(tab.url || "")) return failure(tab, "unsupported", "This page type cannot be read.");
  if (/\.pdf(?:$|[?#])/i.test(tab.url)) return failure(tab, "unsupported", "PDF pages are not supported.");
  const permissionCheck = await awaitBeforeDeadline(
    chrome.permissions.contains({ origins: [`${new URL(tab.url).origin}/*`] }),
    deadline,
  );
  if (permissionCheck.timedOut) return failure(tab, "timeout", "The page read reached its 30 second deadline.");
  const allowed = permissionCheck.value;
  if (!allowed) return failure(tab, "failed", "Site access was not granted to the extension.");
  try {
    const visitedFrames = new Set();
    const results = [];
    let bodyLength = 0;
    let timedOut = false;
    let truncated = false;
    let extractionFailed = false;
    const warnings = [];
    while (Date.now() < deadline) {
      let frameIdResult;
      try {
        frameIdResult = await awaitBeforeDeadline(getTabFrameIds(tab.id), deadline);
      } catch (error) {
        extractionFailed = true;
        warnings.push(error?.message || "Could not inspect page frames.");
        break;
      }
      if (frameIdResult.timedOut) {
        timedOut = true;
        break;
      }
      const frameIds = frameIdResult.value;
      frameIds.sort((left, right) => (left === 0 ? -1 : right === 0 ? 1 : left - right));
      const frameId = frameIds.find((id) => !visitedFrames.has(id));
      if (frameId === undefined) break;
      visitedFrames.add(frameId);
      const remaining = MAX_PAGE_CHARACTERS - bodyLength - (bodyLength ? 2 : 0);
      if (remaining <= 0) {
        truncated = true;
        break;
      }
      let execution;
      try {
        execution = await awaitBeforeDeadline(
          chrome.scripting.executeScript({
            target: { tabId: tab.id, frameIds: [frameId] },
            func: extractVisibleDocument,
            args: [remaining, deadline],
          }),
          deadline + INJECTION_RESULT_GRACE_MS,
        );
      } catch (error) {
        extractionFailed = true;
        warnings.push(error?.message || "Page frame extraction failed.");
        continue;
      }
      if (execution.timedOut) {
        timedOut = true;
        break;
      }
      const frames = execution.value;
      const result = frames[0]?.result;
      if (!result) continue;
      results.push(result);
      bodyLength += result.body.length + (bodyLength ? 2 : 0);
      timedOut ||= result.timedOut;
      truncated ||= result.truncated;
      if (result.truncated || result.timedOut) break;
    }
    timedOut ||= Date.now() >= deadline;
    const currentTabLookup = await awaitBeforeDeadline(
      chrome.tabs.get(tab.id).catch(() => null),
      deadline,
    );
    if (currentTabLookup.timedOut) timedOut = true;
    const currentTab = currentTabLookup.value;
    if (!currentTab || currentTab.url !== reference.url) {
      if (timedOut) {
        const body = results.map((item) => item.body).filter(Boolean).join("\n\n");
        return {
          tabId: tab.id,
          title: tab.title || results[0]?.title || "",
          sourceUrl: safeUrl(tab.url),
          status: "timeout",
          warnings: [...warnings, "The page read reached its 30 second deadline."],
          truncated,
          body,
        };
      }
      return failure(currentTab || tab, "failed", "The selected tab changed while it was being read.");
    }
    const body = results.map((item) => item.body).filter(Boolean).join("\n\n").slice(0, MAX_PAGE_CHARACTERS);
    if (truncated) warnings.push("Page content was truncated at 100,000 characters.");
    if (timedOut) warnings.push("The page read reached its 30 second deadline.");
    return {
      tabId: tab.id,
      title: tab.title || results[0]?.title || "",
      sourceUrl: safeUrl(tab.url),
      status: timedOut ? "timeout" : extractionFailed ? "failed" : body ? "success" : "empty",
      warnings,
      truncated,
      body,
    };
  } catch (error) {
    return failure(tab, "failed", error?.message || "Page extraction failed.");
  }
}

chrome.runtime.onMessageExternal.addListener((message, sender, sendResponse) => {
  if (!isLocalConsoleOrigin(sender.origin || "")) return false;
  if (!message || message.version !== 1 || typeof message.action !== "string") return false;
  (async () => {
    if (message.action === "extension.ping") return { version: 1 };
    if (message.action === "browser.tabs.list") return { version: 1, tabs: await listTabs() };
    if (message.action === "browser.page.read") return { version: 1, result: await readTab(message.reference) };
    return { version: 1, error: "Unsupported extension action." };
  })().then(sendResponse, (error) => sendResponse({ version: 1, error: String(error) }));
  return true;
});
