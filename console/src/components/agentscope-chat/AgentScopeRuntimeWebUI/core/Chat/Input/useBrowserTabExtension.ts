import { useCallback, useEffect, useState } from "react";
import { listBrowserTabs } from "./browserTabReference";

export default function useBrowserTabExtension() {
  const [available, setAvailable] = useState(false);
  const markUnavailable = useCallback(() => setAvailable(false), []);

  useEffect(() => {
    let active = true;
    listBrowserTabs()
      .then(() => active && setAvailable(true))
      .catch(() => active && setAvailable(false));

    return () => {
      active = false;
    };
  }, []);

  return { available, markUnavailable };
}
