import { useEffect, useMemo, useState } from "react";
import { Button, Checkbox, Input, Modal, Spin, message } from "antd";
import { listBrowserTabs, type BrowserTabReference } from "./browserTabReference";

interface BrowserTabPickerProps {
  open: boolean;
  selected: BrowserTabReference[];
  onClose: () => void;
  onConfirm: (tabs: BrowserTabReference[]) => void;
}

export default function BrowserTabPicker({ open, selected, onClose, onConfirm }: BrowserTabPickerProps) {
  const [tabs, setTabs] = useState<BrowserTabReference[]>([]);
  const [chosen, setChosen] = useState<number[]>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    let active = true;
    setChosen(selected.map((tab) => tab.tabId));
    setLoading(true);
    listBrowserTabs().then(setTabs).catch((error: unknown) => {
      if (active) message.error(error instanceof Error ? error.message : "Could not connect to the browser extension.");
    }).finally(() => active && setLoading(false));
    return () => { active = false; };
  }, [open, selected]);

  const filteredTabs = useMemo(() => {
    const query = search.trim().toLowerCase();
    return tabs.filter((tab) => !query || `${tab.title} ${new URL(tab.url).host}`.toLowerCase().includes(query));
  }, [search, tabs]);

  return (
    <Modal
      title="Select browser tabs"
      open={open}
      onCancel={onClose}
      footer={[
        <Button key="cancel" onClick={onClose}>Cancel</Button>,
        <Button key="confirm" type="primary" onClick={() => onConfirm(tabs.filter((tab) => chosen.includes(tab.tabId)))}>Add selected</Button>,
      ]}
      destroyOnHidden
    >
      <Input.Search aria-label="Search tabs" placeholder="Search by title or site" value={search} onChange={(event) => setSearch(event.target.value)} />
      <div style={{ maxHeight: 360, overflowY: "auto", marginTop: 12 }}>
        {loading ? <Spin /> : filteredTabs.length ? filteredTabs.map((tab) => (
          <label key={tab.tabId} style={{ display: "flex", gap: 10, padding: "9px 4px", cursor: "pointer" }}>
            <Checkbox checked={chosen.includes(tab.tabId)} onChange={(event) => setChosen((current) => event.target.checked ? [...current, tab.tabId] : current.filter((id) => id !== tab.tabId))} />
            <span style={{ minWidth: 0, overflow: "hidden" }}>
              <span style={{ display: "block", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{tab.title}</span>
              <span style={{ display: "block", color: "#777", fontSize: 12 }}>{new URL(tab.url).host}</span>
            </span>
          </label>
        )) : <div style={{ padding: 16, color: "#777" }}>{tabs.length ? "No matching tabs" : "No open web tabs"}</div>}
      </div>
    </Modal>
  );
}
