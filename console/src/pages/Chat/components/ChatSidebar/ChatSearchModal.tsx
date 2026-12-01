import { useEffect, useRef, useState } from "react";
import { Button, Input, Modal, Spin } from "antd";
import { request } from "@/api/request";

interface SearchItem {
  id: string;
  session_id: string;
  name: string;
  updated_at: string;
  snippet?: {
    text: string;
    highlights: { start: number; end: number }[];
  } | null;
}
interface SearchPage {
  items: SearchItem[];
  next_cursor: string | null;
  content_unavailable?: boolean;
}

function HighlightedSnippet({
  text,
  highlights,
}: NonNullable<SearchItem["snippet"]>) {
  let position = 0;
  return (
    <div style={{ marginTop: 4 }}>
      {highlights.map(({ start, end }) => {
        const before = text.slice(position, start);
        position = end;
        return (
          <span key={start}>
            {before}
            <mark>{text.slice(start, end)}</mark>
          </span>
        );
      })}
      {text.slice(position)}
    </div>
  );
}

export default function ChatSearchModal({
  open,
  onClose,
  onOpenChat,
}: {
  open: boolean;
  onClose: () => void;
  onOpenChat: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<SearchItem[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [contentUnavailable, setContentUnavailable] = useState(false);
  const version = useRef(0);
  const controller = useRef<AbortController | null>(null);

  const load = async (value: string, next?: string) => {
    const current = ++version.current;
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setLoading(true);
    setFailed(false);
    try {
      const page = await request<SearchPage>("/chats/-/search", {
        method: "POST",
        signal: abort.signal,
        body: JSON.stringify({
          query: value.trim(),
          limit: 20,
          cursor: next || null,
        }),
      });
      if (current !== version.current) return;
      setItems((previous) => {
        const combined = next ? [...previous, ...page.items] : page.items;
        return combined.filter(
          (item, index) =>
            combined.findIndex((other) => other.id === item.id) === index,
        );
      });
      setCursor(page.next_cursor);
      setContentUnavailable(Boolean(page.content_unavailable));
    } catch {
      if (current === version.current) setFailed(true);
    } finally {
      if (current === version.current) setLoading(false);
    }
  };

  useEffect(() => {
    if (!open) {
      ++version.current;
      controller.current?.abort();
      setQuery("");
      setItems([]);
      setCursor(null);
      return;
    }
    setItems([]);
    setCursor(null);
    setContentUnavailable(false);
    const timer = window.setTimeout(() => void load(query), 250);
    return () => {
      window.clearTimeout(timer);
      ++version.current;
      controller.current?.abort();
    };
  }, [open, query]);

  return (
    <Modal
      title="搜索会话"
      open={open}
      onCancel={onClose}
      footer={null}
      destroyOnClose
    >
      <Input
        autoFocus
        aria-label="搜索会话"
        placeholder="搜索标题或消息"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      <div style={{ maxHeight: 400, overflowY: "auto", marginTop: 16 }}>
        {items.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => {
              onClose();
              onOpenChat(item.session_id);
            }}
            style={{
              display: "flex",
              width: "100%",
              justifyContent: "space-between",
              gap: 12,
              padding: "10px 8px",
              border: 0,
              background: "transparent",
              textAlign: "left",
              cursor: "pointer",
            }}
          >
            <div style={{ overflowWrap: "anywhere", minWidth: 0 }}>
              {query.trim() &&
              item.name.toLowerCase().includes(query.trim().toLowerCase())
                ? (() => {
                    const start = item.name
                      .toLowerCase()
                      .indexOf(query.trim().toLowerCase());
                    return (
                      <>
                        {item.name.slice(0, start)}
                        <mark>
                          {item.name.slice(start, start + query.trim().length)}
                        </mark>
                        {item.name.slice(start + query.trim().length)}
                      </>
                    );
                  })()
                : item.name}
              {item.snippet && <HighlightedSnippet {...item.snippet} />}
            </div>
            <time style={{ flexShrink: 0 }}>
              {new Date(item.updated_at).toLocaleDateString()}
            </time>
          </button>
        ))}
        {loading && <Spin />}
        {failed && (
          <div role="alert">
            搜索失败，请重试{" "}
            <Button onClick={() => void load(query, cursor || undefined)}>
              重试
            </Button>
          </div>
        )}
        {!loading && !failed && contentUnavailable && (
          <div role="status">消息正文暂时无法搜索</div>
        )}
        {!loading &&
          !failed &&
          !contentUnavailable &&
          !cursor &&
          items.length === 0 && <div>暂无会话</div>}
        {cursor && !loading && !failed && (
          <Button onClick={() => void load(query, cursor)}>
            {contentUnavailable ? "重试正文搜索" : "加载更多"}
          </Button>
        )}
      </div>
    </Modal>
  );
}
