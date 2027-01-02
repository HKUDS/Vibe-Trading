import type { ThreadDisplayItem, ThreadPage } from "@/lib/api";

export const THREAD_PAGE_LIMIT = 500;

export async function readThread(
  getPage: (after: number, limit: number) => Promise<ThreadPage>,
  superseded?: () => boolean,
): Promise<Pick<ThreadPage, "items" | "cursor">> {
  const items: ThreadDisplayItem[] = [];
  let after = 0;
  for (;;) {
    const page = await getPage(after, THREAD_PAGE_LIMIT);
    if (superseded?.()) throw new DOMException("Session changed", "AbortError");
    items.push(...page.items);
    const last = page.items[page.items.length - 1];
    if (!page.has_more) return { items, cursor: page.cursor };
    if (!last || !Number.isSafeInteger(last.seq) || last.seq <= after) throw new Error("Thread cursor did not advance");
    after = last.seq;
  }
}
