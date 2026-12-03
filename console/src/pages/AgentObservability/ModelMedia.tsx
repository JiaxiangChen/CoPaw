import { useEffect, useRef, useState } from "react";
import { Button } from "antd";
import { buildAuthHeaders } from "@/api/authHeaders";
import { getApiUrl } from "@/api/config";

type Media = { type: "image" | "audio"; media_reference: string | null };

type LocatedMedia = { path: string; media: Media };

function locateMedia(value: unknown, path: string): LocatedMedia[] {
  if (Array.isArray(value)) {
    return value.flatMap((item, index) =>
      locateMedia(item, `${path}[${index}]`),
    );
  }
  if (typeof value !== "object" || value === null) return [];
  const fields = value as Record<string, unknown>;
  if (
    (fields.type === "image" || fields.type === "audio") &&
    "media_reference" in fields
  ) {
    return [{ path, media: fields as Media }];
  }
  return Object.entries(fields).flatMap(([key, item]) =>
    locateMedia(item, path ? `${path}.${key}` : key),
  );
}

function MediaItem({
  item,
  endpoint,
}: {
  item: LocatedMedia;
  endpoint: string;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState(!item.media.media_reference);
  const [loading, setLoading] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      controller.current?.abort();
    },
    [],
  );
  useEffect(
    () => () => {
      if (url) URL.revokeObjectURL(url);
    },
    [url],
  );

  const open = async () => {
    const abort = new AbortController();
    controller.current = abort;
    setLoading(true);
    try {
      const params = new URLSearchParams({
        reference: item.media.media_reference!,
      });
      const response = await fetch(getApiUrl(`${endpoint}&${params}`), {
        headers: buildAuthHeaders(),
        signal: abort.signal,
      });
      if (!response.ok) throw new Error("Unavailable");
      const blob = await response.blob();
      if (!abort.signal.aborted) setUrl(URL.createObjectURL(blob));
    } catch {
      if (!abort.signal.aborted) setUnavailable(true);
    } finally {
      if (!abort.signal.aborted) setLoading(false);
    }
  };
  const onMediaError = () => {
    setUrl(null);
    setUnavailable(true);
  };
  return (
    <div>
      <span>
        {item.media.type === "image" ? "图片" : "音频"} · {item.path}
      </span>{" "}
      {unavailable ? (
        <span>原内容不可回读</span>
      ) : (
        !url && (
          <Button size="small" loading={loading} onClick={() => void open()}>
            查看
          </Button>
        )
      )}
      {url &&
        (item.media.type === "image" ? (
          <img
            src={url}
            onError={onMediaError}
            alt={`图片 ${item.path}`}
            style={{ display: "block", maxWidth: "100%" }}
          />
        ) : (
          <audio
            controls
            src={url}
            onError={onMediaError}
            aria-label={`音频 ${item.path}`}
          />
        ))}
    </div>
  );
}

export default function ModelMedia({
  value,
  endpoint,
}: {
  value: unknown;
  endpoint: string;
}) {
  return (
    <>
      {locateMedia(value, "").map((item) => (
        <MediaItem key={item.path} item={item} endpoint={endpoint} />
      ))}
    </>
  );
}
