import { useCallback, useEffect, useLayoutEffect, useRef } from "react";

const NEAR_BOTTOM_PX = 80;

/** Shows the newest message, unless the reader has scrolled up to older ones. */
export function useStickToBottom<T extends HTMLElement>(content: unknown) {
  const ref = useRef<T | null>(null);
  const stuckRef = useRef(true);

  const toBottom = useCallback(() => {
    const el = ref.current;
    if (el && stuckRef.current) el.scrollTop = el.scrollHeight;
  }, []);

  useLayoutEffect(toBottom, [content, toBottom]);

  // The phone keyboard and a growing text box shrink the list without adding a message.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const observer = new ResizeObserver(toBottom);
    observer.observe(el);
    return () => observer.disconnect();
  }, [toBottom]);

  const onScroll = useCallback(() => {
    const el = ref.current;
    if (el) {
      stuckRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
    }
  }, []);

  const stick = useCallback(() => {
    stuckRef.current = true;
  }, []);

  return { ref, onScroll, stick };
}
