import { describe, expect, it, vi } from "vitest";
import { createWelcomeSkillMentions } from "./welcomeSkillMentions";

const items = [
  {
    id: "skill:browser",
    type: "skill" as const,
    label: "browser",
    name: "browser",
    description: "Use a browser",
  },
];

describe("createWelcomeSkillMentions", () => {
  it("retains every selected occurrence instead of truncating the UI selection", () => {
    const setSelectedContextReferences = vi.fn();
    const mentions = createWelcomeSkillMentions({
      contextReferences: items,
      contextReferencesLoading: false,
      isComposingRef: { current: false },
      loadContextReferences: vi.fn(),
      selectedContextReferences: [],
      setSelectedContextReferences,
    });

    mentions.skillMentions.onChange([...items]);

    expect(setSelectedContextReferences).toHaveBeenCalledWith(items);
  });

  it("reflects updated skill selection in welcome props and stages it before submit", async () => {
    const setSelectedContextReferences = vi.fn();
    const loadContextReferences = vi.fn();

    const initial = createWelcomeSkillMentions({
      contextReferences: items,
      contextReferencesLoading: false,
      isComposingRef: { current: false },
      loadContextReferences,
      selectedContextReferences: [],
      setSelectedContextReferences,
    });
    const updated = createWelcomeSkillMentions({
      contextReferences: items,
      contextReferencesLoading: false,
      isComposingRef: { current: false },
      loadContextReferences,
      selectedContextReferences: items,
      setSelectedContextReferences,
    });

    expect(initial.skillMentions.selected).toEqual([]);
    expect(updated.skillMentions.selected).toEqual(items);

    const inputData = {
      query: "Use the browser skill",
      fileList: [],
    };

    await expect(updated.beforeSubmit(inputData)).resolves.toEqual({
      ...inputData,
      biz_params: { context_references: items },
    });
    expect(setSelectedContextReferences).toHaveBeenCalledWith([]);
  });

  it("exposes a retry action when the available-skill request failed", () => {
    const loadContextReferences = vi.fn();
    const mentions = createWelcomeSkillMentions({
      contextReferences: [],
      contextReferencesError: true,
      contextReferencesLoading: false,
      isComposingRef: { current: false },
      loadContextReferences,
      selectedContextReferences: [],
      setSelectedContextReferences: vi.fn(),
    });

    expect(mentions.skillMentions.error).toBe(true);
    mentions.skillMentions.onRetry?.();
    expect(loadContextReferences).toHaveBeenCalledWith("");
  });
});
