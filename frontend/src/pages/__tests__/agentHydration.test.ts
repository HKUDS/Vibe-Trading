import { expect, it, vi } from "vitest";
import { readThread } from "../agentHydration";
import type { ThreadPage } from "@/lib/api";

const page = { items: [{ seq: 1 }], cursor: 3, has_more: true } as ThreadPage;

it("stops fetching old history when the session changes", async () => {
  const get = vi.fn().mockResolvedValueOnce(page).mockResolvedValue({ ...page, has_more: false });
  await expect(readThread(get, () => true)).rejects.toMatchObject({ name: "AbortError" });
  expect(get).toHaveBeenCalledOnce();
});

it.each([page, { ...page, items: [] }])("rejects non-advancing history instead of looping or truncating", async bad => {
  const get = vi.fn().mockResolvedValueOnce(page).mockResolvedValueOnce(bad).mockResolvedValue({ ...page, has_more: false });
  await expect(readThread(get)).rejects.toThrow();
  expect(get).toHaveBeenCalledTimes(2);
});
