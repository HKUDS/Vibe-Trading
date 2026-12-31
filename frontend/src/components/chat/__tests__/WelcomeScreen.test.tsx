import { MemoryRouter } from "react-router";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "../../../i18n";
import { useSessionsStore } from "@/stores/sessions";
import { PhoneWelcome } from "../PhoneWelcome";
import { WelcomeScreen } from "../WelcomeScreen";

describe("WelcomeScreen", () => {
  const onExample = vi.fn();

  beforeAll(async () => {
    i18n.addResourceBundle(
      "en",
      "translation",
      {
        welcome: {
          quickActions: "Quick actions",
          browseAllExamples: "Browse all examples",
        },
      },
      true,
      true,
    );
    await i18n.changeLanguage("en");
  });

  beforeEach(() => onExample.mockClear());

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("fills the three beginner task prompts without submitting a request", async () => {
    const actions = [
      {
        label: "Research a stock",
        prompt: "Research AAPL: summarize its business, recent financial performance, and key risks using current data. State the sources and dates, and flag missing information.",
      },
      {
        label: "Test a strategy",
        prompt: "Backtest a 20/60-day moving-average strategy on AAPL over the past year. Compare returns and drawdowns with buy-and-hold, and include trading costs. Keep this research-only.",
      },
      {
        label: "Review my holdings",
        prompt: "Summarize my connected accounts and holdings, including concentration and portfolio risks. If no account is connected, explain how to set one up first. Do not place or modify orders.",
      },
    ];
    const user = userEvent.setup();
    render(<WelcomeScreen onExample={onExample} />, { wrapper: MemoryRouter });

    const quickActions = screen.getByRole("group", { name: "Quick actions" });
    expect(within(quickActions).getAllByRole("button")).toHaveLength(3);

    for (const [index, action] of actions.entries()) {
      await user.click(
        within(quickActions).getByRole("button", { name: action.label }),
      );
      expect(onExample).toHaveBeenNthCalledWith(index + 1, action.prompt);
    }
    expect(onExample).toHaveBeenCalledTimes(3);
  });

  it("marks the clicked quick action as selected and moves the selection", async () => {
    const user = userEvent.setup();
    render(<WelcomeScreen onExample={onExample} />, { wrapper: MemoryRouter });

    const quickActions = screen.getByRole("group", { name: "Quick actions" });
    const buttons = within(quickActions).getAllByRole("button");
    for (const button of buttons) {
      expect(button).toHaveAttribute("aria-pressed", "false");
      expect(button).not.toHaveClass("text-primary");
    }

    const portfolio = within(quickActions).getByRole("button", {
      name: "Review my holdings",
    });
    await user.click(portfolio);
    expect(portfolio).toHaveAttribute("aria-pressed", "true");
    expect(portfolio).toHaveClass("text-primary");
    expect(onExample).toHaveBeenCalledTimes(1);

    const research = within(quickActions).getByRole("button", {
      name: "Research a stock",
    });
    await user.click(research);
    expect(portfolio).toHaveAttribute("aria-pressed", "false");
    expect(portfolio).not.toHaveClass("text-primary");
    expect(research).toHaveAttribute("aria-pressed", "true");
    expect(research).toHaveClass("text-primary");
    expect(onExample).toHaveBeenCalledTimes(2);
  });

  it("reveals eight category tabs and switches example cards from the disclosure", async () => {
    const user = userEvent.setup();
    render(<WelcomeScreen onExample={onExample} />, { wrapper: MemoryRouter });

    const trigger = screen.getByRole("button", { name: "Browse all examples" });
    const library = document.getElementById("welcome-example-library");
    expect(library).not.toBeNull();
    expect(library).toHaveAttribute("aria-hidden", "true");
    expect(
      screen.queryByRole("button", { name: /A-Share MACD Strategy/ }),
    ).not.toBeInTheDocument();

    await user.click(trigger);

    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(library).toHaveAttribute("aria-hidden", "false");
    // One category at a time: 8 tab chips, only the active category's cards.
    expect(within(library!).getAllByRole("tab")).toHaveLength(8);
    expect(within(library!).getAllByRole("button")).toHaveLength(4);
    expect(within(library!).getAllByRole("button")[0]).toHaveClass(
      "focus-visible:ring-2",
      "focus-visible:ring-primary/40",
    );
    for (const category of [
      "Multi-market backtests",
      "Research & Analysis",
      "Value Investing",
      "Desk",
      "Document & Web Research",
      "Trade Journal",
      "Trading Connectors",
      "Shadow Account",
    ]) {
      expect(within(library!).getByRole("tab", { name: category })).toBeInTheDocument();
    }

    const firstTab = within(library!).getAllByRole("tab")[0];
    expect(within(library!).getByRole("tabpanel")).toHaveAttribute("aria-labelledby", firstTab.id);
    firstTab.focus();
    await user.keyboard("{ArrowRight}{ArrowRight}");
    expect(within(library!).getByRole("tab", { name: /Value Investing/ })).toHaveFocus();
    expect(within(library!).getByRole("tab", { name: /Value Investing/ })).toHaveAttribute("aria-selected", "true");
    expect(within(library!).getAllByRole("button")).toHaveLength(4);
    expect(within(library!).getByRole("tabpanel")).toHaveAttribute("aria-labelledby", within(library!).getByRole("tab", { name: /Value Investing/ }).id);
    expect(
      within(library!).getByRole("button", { name: /Check if a stock is expensive/ }),
    ).toBeInTheDocument();
  });

  it("closes the example library with Escape and restores focus to its trigger", async () => {
    const user = userEvent.setup();
    render(<WelcomeScreen onExample={onExample} />, { wrapper: MemoryRouter });

    const trigger = screen.getByRole("button", { name: "Browse all examples" });
    await user.click(trigger);
    const library = document.getElementById("welcome-example-library")!;
    const firstExample = within(library).getAllByRole("button")[0];
    firstExample.focus();

    await user.keyboard("{Escape}");

    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(library).toHaveAttribute("aria-hidden", "true");
    expect(trigger).toHaveFocus();
  });

  it("lists featured examples under their own category and fills their prompts", async () => {
    const user = userEvent.setup();
    render(<WelcomeScreen onExample={onExample} />, { wrapper: MemoryRouter });

    expect(screen.queryByRole("region", { name: "Featured examples" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Browse all examples" }));
    const earnings = screen.getByRole("button", { name: i18n.t("welcome.examples.earningsReport") });
    await user.click(earnings);
    expect(onExample).toHaveBeenCalledWith(i18n.t("welcome.examples.earningsReportPrompt"));
    await user.click(screen.getByRole("button", { name: "Browse all examples" }));

    const featured = screen.getByRole("region", { name: "Featured examples" });
    const cards = within(featured).getAllByRole("button");
    expect(cards).toHaveLength(2);

    const expected = [
      ["crossMarketPortfolio", "multiMarketBacktest"],
      ["thesisTracker", "valueInvesting"],
    ];
    for (const [index, [example, category]] of expected.entries()) {
      const trigger = screen.getByRole("button", { name: "Browse all examples" });
      if (index > 0) await user.click(trigger);
      expect(cards[index]).toHaveTextContent(i18n.t(`welcome.categories.${category}`));
      expect(cards[index]).toHaveTextContent(i18n.t(`welcome.examples.${example}`));
      await user.click(cards[index]);
      expect(trigger).toHaveAttribute("aria-expanded", "false");
      expect(onExample).toHaveBeenLastCalledWith(i18n.t(`welcome.examples.${example}Prompt`));
    }
    expect(onExample).toHaveBeenCalledTimes(3);
  });

  it("states the fill hint once and leaves the page's main landmark to the page", () => {
    const { container } = render(<WelcomeScreen onExample={onExample} />, { wrapper: MemoryRouter });

    expect(screen.getAllByText(i18n.t("welcome.tasks.hint"))).toHaveLength(1);
    expect(container.querySelector("main")).toBeNull();
  });

  it("does not render capability chips", () => {
    render(<WelcomeScreen onExample={onExample} />, { wrapper: MemoryRouter });

    expect(screen.queryByText("Finance Skills Library")).not.toBeInTheDocument();
    expect(screen.queryByText("Swarm Agent Teams")).not.toBeInTheDocument();
    expect(screen.queryByText("Shadow Account Backtest")).not.toBeInTheDocument();
  });
});

describe("PhoneWelcome", () => {
  afterEach(() => useSessionsStore.getState().reset());

  it("offers setup and editable prompt shortcuts on first use", async () => {
    const onExample = vi.fn();
    render(<MemoryRouter><PhoneWelcome newChat onExample={onExample} /></MemoryRouter>);
    expect(screen.getByRole("link", { name: i18n.t("setup.title") })).toHaveAttribute("href", "/settings#setup");
    const actions = screen.getByRole("group", { name: i18n.t("welcome.quickActions") });
    expect(within(actions).getAllByRole("button")).toHaveLength(4);
    await userEvent.setup().click(within(actions).getByRole("button", { name: i18n.t("welcome.tasks.research") }));
    expect(onExample).toHaveBeenCalledExactlyOnceWith(i18n.t("welcome.tasks.researchPrompt"));
  });

  it("shows recent conversations without the setup prompt and expands older links", async () => {
    useSessionsStore.setState({
      sessions: ["A", "B", "C", "D"].map(title => ({ title, session_id: "chat " + title })),
    });
    render(<MemoryRouter><PhoneWelcome newChat onExample={vi.fn()} /></MemoryRouter>);
    expect(screen.queryByRole("link", { name: i18n.t("setup.title") })).not.toBeInTheDocument();
    expect(screen.getAllByRole("link")).toHaveLength(3);
    await userEvent.setup().click(screen.getByRole("button", { name: i18n.t("mobile.all") }));
    expect(screen.getByRole("link", { name: "D" })).toHaveAttribute("href", "/agent?session=chat%20D");
  });
});
