import React, { useState } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SkillMentionMenu } from "./index";
import { useSkillMentions, type SkillMentionItem } from "./useSkillMentions";

const items: SkillMentionItem[] = [
  {
    id: "skill:browser",
    type: "skill",
    label: "browser",
    name: "browser",
    description: "Use a browser",
  },
  {
    id: 'mcp_tool:["docs","search"]',
    type: "mcp_tool",
    label: "docs / search",
    server: "docs",
    name: "search",
    description: "Search docs",
  },
  {
    id: "workspace_file:media/report.pdf",
    type: "workspace_file",
    label: "report.pdf",
    root: "media",
    relative_path: "report.pdf",
    description: "media/report.pdf",
  },
  {
    id: "skill:shared",
    type: "skill",
    label: "shared",
    name: "shared",
    description: "A shared skill",
  },
  {
    id: 'mcp_tool:["remote","shared"]',
    type: "mcp_tool",
    label: "shared",
    server: "remote",
    name: "shared",
    description: "A shared MCP tool",
  },
  {
    id: "workspace_file:media/季度@报告.pdf",
    type: "workspace_file",
    label: "季度@报告.pdf",
    root: "media",
    relative_path: "季度@报告.pdf",
    description: "media/季度@报告.pdf",
  },
];

function MentionHarness({
  onOpen = vi.fn(),
  onChange = vi.fn(),
}: {
  onOpen?: (query: string) => void;
  onChange?: (entries: SkillMentionItem[]) => void;
}) {
  const [value, setValue] = useState("");
  const [selected, setSelected] = useState<SkillMentionItem[]>([]);
  const mentions = useSkillMentions({
    items,
    selected,
    onOpen,
    onChange: (entries) => {
      setSelected(entries);
      onChange(entries);
    },
    value,
    onValueChange: setValue,
  });
  return (
    <>
      <textarea
        aria-label="消息"
        value={value}
        onChange={(event) =>
          mentions.handleInputValueChange(
            event.target.value,
            event.target.selectionStart ?? event.target.value.length,
          )
        }
        onKeyDown={mentions.handleKeyDown}
      />
      <output aria-label="输入值">{value}</output>
      <SkillMentionMenu
        activeIndex={mentions.activeIndex}
        open={mentions.open}
        items={mentions.filteredItems}
        query={mentions.query}
        loading={mentions.loading}
        onSelect={mentions.select}
      />
    </>
  );
}

describe("SkillMentions", () => {
  afterEach(cleanup);

  it("groups context references in a fixed order and shows the blank-query hint", () => {
    render(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={items}
        onSelect={vi.fn()}
      />,
    );
    expect(screen.getByText("技能")).toBeInTheDocument();
    expect(screen.getByText("MCP 工具")).toBeInTheDocument();
    expect(screen.getByText("文件")).toBeInTheDocument();
    expect(screen.getByText("输入以搜索工具和文件")).toBeInTheDocument();
    expect(screen.getByRole("listbox")).toHaveStyle({
      maxHeight: "300px",
      overflowX: "hidden",
      overflowY: "auto",
    });
  });

  it("selects a typed item once and preserves atomic display text", () => {
    const onChange = vi.fn();
    render(<MentionHarness onChange={onChange} />);
    const input = screen.getByRole("textbox", { name: "消息" });
    fireEvent.change(input, { target: { value: "请用 @" } });
    fireEvent.click(screen.getByRole("option", { name: /docs \/ search/ }));
    expect(onChange).toHaveBeenCalledWith([items[1]]);
    expect(screen.getByRole("status", { name: "输入值" }).textContent).toBe(
      "请用 @docs/search ",
    );
  });

  it("does not reopen the menu when ordinary text follows a selected reference", () => {
    const onOpen = vi.fn();
    render(<MentionHarness onOpen={onOpen} />);
    const input = screen.getByRole("textbox", { name: "消息" });
    fireEvent.change(input, { target: { value: "请用 @" } });
    fireEvent.click(screen.getByRole("option", { name: /docs \/ search/ }));

    fireEvent.change(input, {
      target: { value: "请用 @docs/search 后续文本" },
    });

    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("keeps empty groups out of the menu and renders one unified empty state", () => {
    render(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={[]}
        query="none"
        onSelect={vi.fn()}
      />,
    );
    expect(screen.getByTestId("context-reference-empty-state")).toHaveStyle({
      justifyContent: "center",
    });
    expect(screen.getByText("未找到匹配的上下文引用")).toBeInTheDocument();
    expect(screen.queryByText("技能")).toBeNull();
  });

  it("keeps result rows mounted while a refresh is loading", () => {
    render(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={items}
        loading
        onSelect={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("option", { name: /^browser/ }),
    ).toBeInTheDocument();
    expect(screen.getByRole("listbox")).toHaveAttribute("aria-busy", "true");
  });

  it("delays the loading indicator and keeps it visible briefly", () => {
    vi.useFakeTimers();
    const { rerender } = render(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={items}
        loading
        onSelect={vi.fn()}
      />,
    );

    expect(
      screen.queryByRole("status", { name: "加载上下文引用中…" }),
    ).toBeNull();
    act(() => vi.advanceTimersByTime(249));
    expect(
      screen.queryByRole("status", { name: "加载上下文引用中…" }),
    ).toBeNull();

    act(() => vi.advanceTimersByTime(1));
    expect(
      screen.getByRole("status", { name: "加载上下文引用中…" }),
    ).toBeInTheDocument();

    rerender(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={items}
        onSelect={vi.fn()}
      />,
    );
    act(() => vi.advanceTimersByTime(149));
    expect(
      screen.getByRole("status", { name: "加载上下文引用中…" }),
    ).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(1));
    expect(
      screen.queryByRole("status", { name: "加载上下文引用中…" }),
    ).toBeNull();
    vi.useRealTimers();
  });

  it("keeps the no-results layout mounted through a non-matching refresh", () => {
    const { rerender } = render(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={[]}
        loading
        query="not-found"
        onSelect={vi.fn()}
      />,
    );
    expect(screen.getByTestId("context-reference-empty-state")).toHaveStyle({
      minHeight: "112px",
    });
    expect(screen.getByRole("listbox")).toHaveAttribute("aria-busy", "true");

    rerender(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={[]}
        query="not-found-more"
        onSelect={vi.fn()}
      />,
    );
    expect(screen.getByTestId("context-reference-empty-state")).toHaveStyle({
      minHeight: "112px",
    });
  });

  it("left-aligns every compact result row", () => {
    render(
      <SkillMentionMenu
        activeIndex={0}
        open
        items={items}
        onSelect={vi.fn()}
      />,
    );
    expect(screen.getByRole("option", { name: /^browser/ })).toHaveStyle({
      justifyContent: "flex-start",
    });
  });

  it("debounces a search and reloads the blank default after the query is cleared", () => {
    vi.useFakeTimers();
    const onOpen = vi.fn();
    render(<MentionHarness onOpen={onOpen} />);
    const input = screen.getByRole("textbox", { name: "消息" });
    fireEvent.change(input, { target: { value: "@report" } });
    act(() => vi.advanceTimersByTime(200));
    fireEvent.change(input, { target: { value: "@" } });
    expect(onOpen).toHaveBeenLastCalledWith("");
    vi.useRealTimers();
  });

  it("supports keyboard navigation and closes on Escape", () => {
    render(<MentionHarness />);
    const input = screen.getByRole("textbox", { name: "消息" });
    fireEvent.change(input, { target: { value: "@" } });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(
      screen.getByRole("option", { name: /docs \/ search/ }),
    ).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "ArrowUp" });
    expect(screen.getByRole("option", { name: /^browser/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    fireEvent.keyDown(input, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("searches and selects a filename containing @", () => {
    vi.useFakeTimers();
    try {
      const onOpen = vi.fn();
      const onChange = vi.fn();
      render(<MentionHarness onOpen={onOpen} onChange={onChange} />);
      const input = screen.getByRole("textbox", { name: "消息" });
      fireEvent.change(input, { target: { value: "分析 @季度@" } });
      fireEvent.change(input, { target: { value: "分析 @季度@报告.pdf" } });
      act(() => vi.advanceTimersByTime(200));
      expect(onOpen).toHaveBeenLastCalledWith("季度@报告.pdf");
      fireEvent.keyDown(input, { key: "Enter" });
      expect(onChange).toHaveBeenCalledWith([items[5]]);
      expect(input).toHaveValue("分析 @季度@报告.pdf ");
    } finally {
      vi.useRealTimers();
    }
  });

  it("records each repeated selection while preserving duplicate mention text", () => {
    const onChange = vi.fn();
    render(<MentionHarness onChange={onChange} />);
    const input = screen.getByRole("textbox", { name: "消息" });
    fireEvent.change(input, { target: { value: "@browser" } });
    fireEvent.click(screen.getByRole("option", { name: /^browser/ }));
    fireEvent.change(input, {
      target: {
        value: "@browser @browser",
        selectionStart: "@browser @browser".length,
      },
    });
    fireEvent.click(screen.getByRole("option", { name: /^browser/ }));

    expect(onChange).toHaveBeenLastCalledWith([items[0], items[0]]);
    expect(onChange).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("status", { name: "输入值" })).toHaveTextContent(
      "@browser @browser",
    );
  });
});
