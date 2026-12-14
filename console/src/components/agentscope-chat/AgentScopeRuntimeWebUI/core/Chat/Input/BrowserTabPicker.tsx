import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button, Checkbox, Input, Modal, Spin, message } from "antd";
import { ArrowLeftOutlined, ReloadOutlined } from "@ant-design/icons";
import {
  listBrowserTabs,
  type BrowserTabReference,
} from "./browserTabReference";
import styles from "./BrowserTabPicker.module.less";

interface BrowserTabPickerProps {
  open: boolean;
  selected: BrowserTabReference[];
  inline?: boolean;
  onClose?: () => void;
  onBack?: () => void;
  onConfirm: (tabs: BrowserTabReference[]) => void;
}

export default function BrowserTabPicker({
  open,
  selected,
  inline = false,
  onClose,
  onBack,
  onConfirm,
}: BrowserTabPickerProps) {
  const [tabs, setTabs] = useState<BrowserTabReference[]>([]);
  const [chosen, setChosen] = useState<number[]>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const requestId = useRef(0);

  const loadTabs = useCallback(() => {
    const currentRequestId = ++requestId.current;
    setLoading(true);
    setTabs([]);
    setLoadError(null);
    listBrowserTabs()
      .then((nextTabs) => {
        if (requestId.current === currentRequestId) setTabs(nextTabs);
      })
      .catch((error: unknown) => {
        if (requestId.current !== currentRequestId) return;
        const reason =
          error instanceof Error
            ? error.message
            : "Could not connect to the browser extension.";
        setLoadError(reason);
        message.error(reason);
      })
      .finally(() => {
        if (requestId.current === currentRequestId) setLoading(false);
      });
  }, []);

  useEffect(() => {
    if (!open) return;
    setChosen(selected.map((tab) => tab.tabId));
    loadTabs();
    return () => {
      requestId.current += 1;
    };
  }, [loadTabs, open, selected]);

  const filteredTabs = useMemo(() => {
    const query = search.trim().toLowerCase();
    return tabs.filter(
      (tab) =>
        !query ||
        `${tab.title} ${new URL(tab.url).host}`.toLowerCase().includes(query),
    );
  }, [search, tabs]);

  if (!open) return null;

  const pickerContent = (
    <>
      <div data-menu-keep-open>
        <Input.Search
          aria-label="Search tabs"
          placeholder="Search by title or site"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
      </div>
      <div className={styles.list} data-menu-keep-open>
        {loading ? (
          <Spin className={styles.loading} />
        ) : loadError ? (
          <div className={styles.empty}>
            {loadError}
            <Button type="link" onClick={loadTabs}>
              Retry
            </Button>
          </div>
        ) : filteredTabs.length ? (
          filteredTabs.map((tab) => (
            <label key={tab.tabId} className={styles.tab}>
              <Checkbox
                checked={chosen.includes(tab.tabId)}
                onChange={(event) =>
                  setChosen((current) =>
                    event.target.checked
                      ? [...current.filter((id) => id !== tab.tabId), tab.tabId]
                      : current.filter((id) => id !== tab.tabId),
                  )
                }
              />
              <span className={styles.tabText}>
                <span className={styles.title}>
                  {tab.title || new URL(tab.url).host}
                </span>
                <span className={styles.host}>{new URL(tab.url).host}</span>
              </span>
            </label>
          ))
        ) : (
          <div className={styles.empty}>
            {tabs.length ? "No matching tabs" : "No open web tabs"}
          </div>
        )}
      </div>
      {inline ? (
        <div className={styles.footer}>
          <Button
            type="primary"
            block
            onClick={() =>
              onConfirm(tabs.filter((tab) => chosen.includes(tab.tabId)))
            }
            disabled={loading || Boolean(loadError)}
          >
            Add selected{chosen.length ? ` (${chosen.length})` : ""}
          </Button>
        </div>
      ) : null}
    </>
  );

  if (!inline) {
    return (
      <Modal
        title="Select browser tabs"
        open={open}
        onCancel={onClose}
        footer={[
          <Button key="cancel" onClick={onClose}>
            Cancel
          </Button>,
          <Button
            key="confirm"
            type="primary"
            onClick={() =>
              onConfirm(tabs.filter((tab) => chosen.includes(tab.tabId)))
            }
            disabled={loading || Boolean(loadError)}
          >
            Add selected
          </Button>,
        ]}
        destroyOnHidden
      >
        {pickerContent}
      </Modal>
    );
  }

  return (
    <div className={styles.picker}>
      <div className={styles.header} data-menu-keep-open>
        <Button
          type="text"
          size="small"
          icon={<ArrowLeftOutlined />}
          onClick={onBack || onClose}
        >
          Back
        </Button>
        <span>Browser tabs</span>
        <Button
          type="text"
          size="small"
          icon={<ReloadOutlined />}
          aria-label="Refresh tabs"
          onClick={loadTabs}
          disabled={loading}
        />
      </div>
      {pickerContent}
    </div>
  );
}
