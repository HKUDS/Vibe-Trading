import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import i18n from "@/i18n";
import { SidebarNavigation } from "../SidebarNavigation";
import { NAVIGATION_ITEMS } from "../navigation";
import { PageHelp } from "../PageHelp";
import { CommandPalette } from "@/components/command/CommandPalette";

beforeAll(async () => { await i18n.changeLanguage("en"); });
function renderNavigation(path = "/", compact = false) {
  return render(<MemoryRouter initialEntries={[path]}>
    <SidebarNavigation expanded={!compact} onToggleColumn={() => {}} onSearch={() => {}} drawerOpen={false} />
    <PageHelp />
  </MemoryRouter>);
}

it("links every inventory destination directly with a localized name, tooltip and a unique icon", () => {
  renderNavigation();
  const rail = within(screen.getByRole("navigation"));
  fireEvent.click(rail.getByRole("button", { name: i18n.t("navigation.menu") }));
  const icons = new Set<string>();
  for (const { id, to } of NAVIGATION_ITEMS) {
    const label = i18n.t(id === "desk" ? "desk.title" : `layout.${id}`);
    const link = rail.getByRole("link", { name: label });
    expect(link).toHaveAttribute("href", to);
    expect(link.title).toContain(label);
    icons.add(link.querySelector("svg")!.innerHTML);
  }
  expect(icons.size).toBe(NAVIGATION_ITEMS.length);
  expect(rail.queryByRole("button", { name: "Tools" })).toBeNull();
});

it("retains labels and help in a compact sidebar, including nested factor routes", () => {
  renderNavigation("/alpha-zoo/compare", true);
  const link = screen.getByRole("link", { name: "Factor research" });
  expect(link).toHaveAttribute("aria-current", "page");
  expect(link).toHaveAttribute("title", expect.stringContaining("stock-selection signals"));
  expect(screen.getByRole("navigation").querySelectorAll('[aria-current="page"]')).toHaveLength(1);
});

it("explains the backtest prerequisite and the separate location of chat-generated documents", () => {
  renderNavigation("/reports");
  fireEvent.click(screen.getByText("How to use Backtest reports"));
  expect(screen.getByText(/Download PDFs and other chat-generated documents/)).toBeVisible();
  expect(screen.getByRole("link", { name: "Start with the research assistant" })).toHaveAttribute("href", "/");
});

it("resets page help on navigation and states the scheduler prerequisite", () => {
  renderNavigation("/reports");
  fireEvent.click(screen.getByText("How to use Backtest reports"));
  fireEvent.click(screen.getByRole("link", { name: "Automations" }));
  const summary = screen.getByText("How to use Automations");
  expect(summary.closest("details")).not.toHaveAttribute("open");
  fireEvent.click(summary);
  expect(screen.getByText(/local scheduler must be enabled/)).toBeVisible();
});

it("shows every destination in the compact sidebar", () => {
  renderNavigation("/", true);
  for (const {to} of NAVIGATION_ITEMS) expect(screen.getByRole("navigation").querySelector('a[href="'+to+'"]')).toBeVisible();
});

it("links paper accounts and explains completed-session simulation", () => {
  renderNavigation("/paper-trading");
  expect(screen.getByRole("link", { name: "Paper trading" })).toHaveAttribute("aria-current", "page");
  fireEvent.click(screen.getByText("How to use Paper trading"));
  expect(screen.getByText(/No broker orders are sent/)).toBeVisible();
  expect(screen.getByText(/When enabled, daily settlement runs about 30 minutes after close. Only exceptions trigger AI diagnosis/)).toBeVisible();
});

it("keeps market news directly below projects without opening the feature menu", () => {
  renderNavigation("/news");
  const news = screen.getByRole("link", { name: "Market news" });
  expect(news.previousElementSibling).toBe(screen.getByRole("link", { name: "Research projects" }));
  expect(news).toHaveAttribute("aria-current", "page");
});

it("opens market news from the Chinese news keyword", async () => {
  await i18n.changeLanguage("zh-CN");
  try {
    render(<MemoryRouter><Routes>
      <Route path="/" element={<CommandPalette open onClose={() => {}}/>}/>
      <Route path="/news" element={<h1>市场快讯</h1>}/>
    </Routes></MemoryRouter>);
    const input = screen.getByRole("combobox");
    fireEvent.change(input, { target: { value: "新闻" } });
    expect(await screen.findByRole("option", { name: "市场快讯" })).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByRole("heading", { name: "市场快讯" })).toBeVisible();
  } finally { await i18n.changeLanguage("en"); }
});
