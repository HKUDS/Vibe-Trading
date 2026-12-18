// Keep component imports stable. Give each test a fresh instance of the real
// hook, including its private in-memory maps, without reloading whole pages.
type DraftModule = typeof import("@/hooks/useAnalysisState");
let current: DraftModule;
vi.mock("@/hooks/useAnalysisState", () => ({
  useAnalysisState<T extends object>(key: string, initial: T) {
    return current.useAnalysisState(key, initial);
  },
}));

beforeEach(async () => {
  vi.resetModules();
  current = await vi.importActual<DraftModule>("@/hooks/useAnalysisState");
  for (const key of Object.keys(sessionStorage)) {
    if (key.startsWith("vibe-analysis-v1:")) sessionStorage.removeItem(key);
  }
});
