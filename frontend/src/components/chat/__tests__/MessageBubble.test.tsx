import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "@/i18n";
import { MessageBubble } from "../MessageBubble";
import type { AgentMessage } from "@/types/agent";
import type { StoredAgentMessage } from "@/stores/agent";

// Mock react-markdown (heavy dependency, renders raw content in tests)
vi.mock("react-markdown", () => ({
  default: ({ children }: { children: string }) => <div data-testid="markdown">{children}</div>,
}));
vi.mock("remark-gfm", () => ({ default: () => {} }));
vi.mock("rehype-highlight", () => ({ default: () => {} }));

// Mock RunCompleteCard (complex component with ECharts)
vi.mock("../RunCompleteCard", () => ({
  RunCompleteCard: ({ msg }: { msg: AgentMessage }) => (
    <div data-testid="run-complete-card">Run: {msg.runId}</div>
  ),
}));

function makeMsg(overrides: Partial<StoredAgentMessage> = {}): StoredAgentMessage {
  return {
    id: "msg-1",
    type: "answer",
    content: "test",
    timestamp: new Date(2024, 0, 1, 14, 30).getTime(),
    ...overrides,
  };
}

describe("MessageBubble", () => {
  beforeAll(() => {
    i18n.addResource("en", "translation", "messageBubble.retry", "Try again");
  });

  describe("user messages", () => {
    it("renders user content in the bounded neutral bubble without an avatar or timestamp", () => {
      render(
        <MessageBubble msg={makeMsg({ type: "user", content: "Hello agent!" })} />,
      );
      const bubble = screen.getByText("Hello agent!");
      expect(bubble).toHaveClass(
        "max-h-[40vh]",
        "overflow-y-auto",
        "break-words",
        "rounded-[18px]",
        "bg-muted",
        "px-4",
        "py-3",
        "text-[15px]",
        "text-foreground",
      );
      expect(bubble).not.toHaveClass("rounded-tr-sm");
      expect(screen.queryByText("14:30")).not.toBeInTheDocument();
      expect(bubble.querySelector("svg")).toBeNull();
    });

    it("copies the prompt to the clipboard and announces success", async () => {
      const user = userEvent.setup();
      render(
        <MessageBubble msg={makeMsg({ type: "user", content: "Copy this prompt" })} />,
      );

      await user.click(screen.getByRole("button", { name: "Copy" }));

      expect(await navigator.clipboard.readText()).toBe("Copy this prompt");
      expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
      expect(screen.getByRole("status")).toHaveTextContent("Copied");
    });

    it("renders safe request metadata without exposing an attachment path", () => {
      render(
        <MessageBubble
          msg={makeMsg({
            type: "user",
            content: "Analyze this",
            meta: {
              attachment: { filename: "trades.csv" },
              deskMode: true,
            },
          })}
        />,
      );
      expect(screen.getByText("trades.csv")).toBeInTheDocument();
      expect(screen.getByText(i18n.t("agent.deskModeChip" as never))).toBeInTheDocument();
      expect(screen.queryByText(/\/private\/tmp|file_path|path:/i)).not.toBeInTheDocument();
      expect(screen.getByText("trades.csv").parentElement).toHaveClass(
        "bg-background/60",
        "text-muted-foreground",
      );
    });

    it("renders every attachment in a multi-file request", () => {
      render(
        <MessageBubble
          msg={makeMsg({
            type: "user",
            content: "Compare these",
            meta: {
              attachments: [
                { filename: "report.pdf" },
                { filename: "chart.png" },
              ],
            },
          })}
        />,
      );
      expect(screen.getByText("report.pdf")).toBeInTheDocument();
      expect(screen.getByText("chart.png")).toBeInTheDocument();
    });
  });

  describe("answer messages", () => {
    it("keeps phone copy, duration and fork in one secondary menu", async () => {
      vi.spyOn(window, "matchMedia").mockReturnValue({
        matches: true,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      } as unknown as MediaQueryList);
      userEvent.setup();
      const onFork = vi.fn();
      render(<MessageBubble msg={makeMsg({ content: "Phone analysis", elapsed_ms: 2340 })} onFork={onFork} />);
      const trigger = screen.getByLabelText("More options", { selector: "summary" });
      expect(screen.getByRole("button", { name: "Copy" })).not.toBeVisible();
      expect(screen.getByText("2.3 s")).not.toBeVisible();

      fireEvent.click(trigger);
      expect(screen.getByRole("button", { name: "Copy" })).toBeVisible();
      expect(screen.getByText("2.3 s")).toBeVisible();
      await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Copy" })); });
      expect(await navigator.clipboard.readText()).toBe("Phone analysis");
      expect(screen.getByRole("button", { name: "Copied" })).toBeVisible();
      fireEvent.click(screen.getByRole("button", { name: i18n.t("agent.forkFromHere") }));
      expect(onFork).toHaveBeenCalledOnce();
      expect(trigger.parentElement).not.toHaveAttribute("open");
    });

    it("returns keyboard focus from the phone action menu on Escape", () => {
      vi.spyOn(window, "matchMedia").mockReturnValue({
        matches: true,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      } as unknown as MediaQueryList);
      render(<MessageBubble msg={makeMsg({ content: "Analysis" })} />);
      const trigger = screen.getByLabelText("More options", { selector: "summary" });
      fireEvent.click(trigger);
      expect(trigger.parentElement).toHaveAttribute("open");
      const copy = screen.getByRole("button", { name: "Copy" });
      copy.focus();
      fireEvent.keyDown(copy, { key: "Escape" });
      expect(trigger).toHaveFocus();
      expect(trigger.parentElement).not.toHaveAttribute("open");
    });

    it("leaves the desktop fork control to its existing owner", () => {
      render(<MessageBubble msg={makeMsg()} onFork={vi.fn()} />);
      expect(screen.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: i18n.t("agent.forkFromHere") })).not.toBeInTheDocument();
    });

    it("renders markdown content", () => {
      render(<MessageBubble msg={makeMsg({ type: "answer", content: "Here is the **analysis**" })} />);
      expect(screen.getByTestId("markdown")).toHaveTextContent("Here is the **analysis**");
    });

    it("uses the streaming-compatible content shape and omits the timestamp", () => {
      const { container } = render(
        <MessageBubble msg={makeMsg({ type: "answer", content: "Analysis" })} />,
      );
      expect(screen.getByTestId("markdown").parentElement).toHaveClass(
        "prose",
        "text-[15px]",
      );
      expect(container.firstElementChild?.children[1]).toHaveClass(
        "flex-1",
        "min-w-0",
        "space-y-1.5",
      );
      expect(screen.queryByText("14:30")).not.toBeInTheDocument();
    });

    it("exposes the copy action to keyboard focus and announces success", async () => {
      render(<MessageBubble msg={makeMsg({ type: "answer", content: "Analysis" })} />);
      const copyButton = screen.getByRole("button", { name: "Copy" });
      expect(copyButton).toHaveClass("focus-visible:opacity-100");

      const user = userEvent.setup();
      await user.click(copyButton);

      expect(screen.getByRole("button", { name: "Copied" })).toBeInTheDocument();
      expect(screen.getByRole("status")).toHaveTextContent("Copied");
    });

    it("carries rounded seconds into the next minute", () => {
      render(<MessageBubble msg={makeMsg({ type: "answer", elapsed_ms: 119850 })} />);
      expect(screen.getByText("2m 0s")).toBeInTheDocument();
    });

    it("shows the total response time without exposing token counts", () => {
      render(<MessageBubble msg={makeMsg({ type: "answer", elapsed_ms: 2340 })} />);
      expect(screen.getByText("2.3 s")).toBeInTheDocument();
      expect(screen.queryByText(/token/i)).not.toBeInTheDocument();
    });

  });

  describe("error messages", () => {
    it("renders error content with danger styling", () => {
      render(<MessageBubble msg={makeMsg({ type: "error", content: "Execution failed" })} />);
      expect(screen.getByText("Execution failed")).toBeInTheDocument();
    });

    it("shows retry button when onRetry is provided", () => {
      const onRetry = vi.fn();
      render(<MessageBubble msg={makeMsg({ type: "error", content: "Something broke" })} onRetry={onRetry} />);
      expect(screen.getByRole("button")).toBeInTheDocument();
    });

    it("calls onRetry when retry button is clicked", async () => {
      const onRetry = vi.fn();
      const msg = makeMsg({ type: "error", content: "Something broke" });
      render(<MessageBubble msg={msg} onRetry={onRetry} />);

      const user = userEvent.setup();
      await user.click(screen.getByRole("button"));
      expect(onRetry).toHaveBeenCalledWith(msg);
    });

    it("shows the timeout hint as muted text above a short retry action", () => {
      render(
        <MessageBubble
          msg={makeMsg({ type: "error", content: "Execution timed out after 600s" })}
          onRetry={vi.fn()}
        />,
      );
      const hint = screen.getByText(/Timed out/);
      const retry = screen.getByRole("button", { name: "Try again" });

      expect(hint.tagName).toBe("P");
      expect(hint).toHaveClass("text-muted-foreground");
      expect(retry).toHaveTextContent("Try again");
      expect(retry).not.toHaveTextContent(hint.textContent ?? "");
      expect(hint.compareDocumentPosition(retry) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
  });

  describe("run_complete messages", () => {
    it("renders RunCompleteCard when runId is present", () => {
      render(<MessageBubble msg={makeMsg({ type: "run_complete", runId: "run-42" })} />);
      expect(screen.getByTestId("run-complete-card")).toBeInTheDocument();
      expect(screen.getByText("Run: run-42")).toBeInTheDocument();
    });
  });

  describe("fallback", () => {
    it("renders content for unknown message types", () => {
      render(<MessageBubble msg={makeMsg({ type: "thinking", content: "analyzing data..." })} />);
      expect(screen.getByText("analyzing data...")).toBeInTheDocument();
    });

    it("renders null for empty content on unknown types", () => {
      const { container } = render(<MessageBubble msg={makeMsg({ type: "thinking", content: "" })} />);
      expect(container.innerHTML).toBe("");
    });
  });
});

it("downloads only the verified output via its session, sequence and digest", async () => {
  const file = { filename: "ledger.csv", session_id: "demo", seq: 9, sha256: "a".repeat(64) };
  const download = vi.spyOn(await import("@/lib/api"), "downloadWrittenOutput").mockResolvedValue();
  render(<MessageBubble msg={makeMsg({ content: "another.csv", meta: { outputs: [file] } })} />);
  expect(screen.queryByRole("button", { name: /another.csv/ })).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: /ledger.csv/ }));
  expect(download).toHaveBeenCalledWith(file);
  download.mockRestore();
});
