import { useLayoutEffect, useRef, type RefObject } from "react";
import { useOutletContext } from "react-router";

export interface ReadingPosition {
  session: string;
  rows: number;
  index: number;
  offset: number;
  scrollTop: number;
}

export function restoreReading(el: HTMLDivElement, saved: ReadingPosition) {
  const row = el.querySelector<HTMLElement>(`[data-msg-idx="${saved.index}"]`);
  el.scrollTop = row
    ? el.scrollTop + row.getBoundingClientRect().top - el.getBoundingClientRect().top - saved.offset
    : saved.scrollTop;
}

// Only keep the last reader's position while the layout is mounted. A person
// checking a report should return to the same paragraph even if a turn finished.
export function usePhoneReading(session: string | null, list: RefObject<HTMLDivElement | null>, rows: number) {
  const last = useOutletContext<RefObject<ReadingPosition | null> | null>();
  const saved = useRef<ReadingPosition | null>(null);
  const count = useRef(rows);
  useLayoutEffect(() => { count.current = rows; }, [rows]);
  useLayoutEffect(() => {
    const el = list.current;
    saved.current = last?.current && last.current.session === session ? last.current : null;
    if (!el || !session || !last) return;
    last.current = null;
    // Cached messages render before the network round trip. Avoid a flash
    // of the first paragraph on a slow connection.
    if (saved.current) restoreReading(el, saved.current);
    return () => {
      // A suspended render or StrictMode may detach the reader before the
      // first history response. Keep the anchor until it was actually used.
      if (saved.current) {
        last.current = saved.current;
        return;
      }
      if (el.scrollHeight - el.clientHeight - el.scrollTop < 100) return;
      const top = el.getBoundingClientRect().top;
      const row = Array.from(el.querySelectorAll<HTMLElement>("[data-msg-idx]"))
        .find(node => node.getBoundingClientRect().bottom > top);
      if (!row) return;
      last.current = {
        session, rows: count.current, index: Number(row.dataset.msgIdx),
        offset: row.getBoundingClientRect().top - top, scrollTop: el.scrollTop,
      };
    };
  }, [last, list, session]);
  return saved;
}
