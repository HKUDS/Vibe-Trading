import { expect, it, vi } from "vitest";

it("loads the saved language before mounting a direct link, without gating later changes", async () => {
  vi.resetModules();
  localStorage.setItem("i18nextLng", "zh-CN");
  try {
    const locale = await import("../index");
    const initial = locale.initialLocaleReady;
    expect(initial).toBeDefined();
    await initial;
    expect(locale.default.t("layout.newChat")).toBe("新建对话");
    await locale.default.changeLanguage("en");
    expect(locale.initialLocaleReady).toBe(initial);
    expect(locale.default.t("layout.newChat")).toBe("New Chat");
  } finally {
    localStorage.removeItem("i18nextLng");
  }
});
