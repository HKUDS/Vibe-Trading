import { ComposerDrafts } from "../ComposerDrafts";
import { createRef, memo, StrictMode } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "../../../i18n";
import { api } from "@/lib/api";
import { Composer, type ComposerHandle } from "../Composer";
import { toast } from "sonner";
import { MAX_MESSAGE_CHARS, DESK_PROMPT_PREFIX } from "@/lib/chatPrompt";

vi.mock("@/lib/api", () => ({
  api: { uploadFile: vi.fn(), transcribeVoice: vi.fn() },
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

const baseProps = {
  streaming: false,
  hasCompletedTurn: false,
  showExport: false,
  canExport: false,
  goalComposerActive: false,
  deskMode: false,
  onSubmit: vi.fn(),
  onCancel: vi.fn(),
  onExport: vi.fn(),
  onStartGoal: vi.fn(),
  onCancelGoal: vi.fn(),
  onStartDesk: vi.fn(),
  onCancelDesk: vi.fn(),
};

describe("Composer", () => {
  it("invites queued follow-ups and reserves status text for a locked input", () => {
    const { rerender } = render(<Composer {...baseProps} streaming canQueue activityLabel="Working" />);
    const input = screen.getByRole("textbox");
    expect(input).toHaveAttribute("placeholder", i18n.t("turn.followUp"));
    expect(input).toHaveAccessibleDescription(i18n.t("agent.queue.placeholder"));
    expect(input).not.toHaveAttribute("readonly");
    rerender(<Composer {...baseProps} streaming canQueue={false} activityLabel="Working" />);
    expect(input).toHaveAttribute("placeholder", "Working");
    expect(input).toHaveAttribute("readonly");
    expect(input).not.toHaveAttribute("aria-describedby");
  });

  it("keeps an attached strategy out of the editable question and submits its original reference", async () => {
    const initialDraft = 'Simulate · run_id="20261219_232649_31_33798a"';
    const onSubmit = vi.fn();
    render(<Composer {...baseProps} initialDraft={initialDraft} paperLabel="510300.SH" onSubmit={onSubmit}/>);
    const input = screen.getByRole("textbox");
    expect(input).toHaveValue("Simulate");
    expect(screen.getByText("510300.SH")).toBeVisible();
    expect(screen.queryByText('run_id="20261219_232649_31_33798a"')).not.toBeInTheDocument();
    fireEvent.change(input,{target:{value:"Simulate daily"}});
    fireEvent.keyDown(input,{key:"Enter",code:"Enter"});
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith('Simulate daily · run_id="20261219_232649_31_33798a"', []));
  });

  it("keeps mode choices in the plus menu without duplicating them under the draft", () => {
    render(<Composer {...baseProps} />);
    expect(screen.queryByRole("button", {name: i18n.t("agent.researchGoal")})).toBeNull();
    fireEvent.click(screen.getByRole("button", {name: i18n.t("agent.moreOptions")}));
    for (const label of ["agent.uploadFile", "agent.researchGoal", "agent.agentDesk"] as const) {
      expect(screen.getByRole("menuitem", {name: i18n.t(label)})).toBeVisible();
    }
  });

  it.each(["checkConnector", "analyzePortfolio"] as const)("adds %s to the draft without sending", action => {
    render(<Composer {...baseProps} />);
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "Only read" } });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("agent.moreOptions") }));
    fireEvent.click(screen.getByRole("menuitem", { name: i18n.t(`agent.${action}`) }));
    expect(input).toHaveValue("Only read\n\n" + i18n.t(`welcome.examples.${action}Prompt`));
    expect(baseProps.onSubmit).not.toHaveBeenCalled();
  });

  it("hides the keyboard shortcut hint for coarse pointers", () => {
    render(<Composer {...baseProps} />);
    expect(screen.getByText(i18n.t("agent.inputHint"))).toHaveClass("[@media(pointer:coarse)]:hidden");
  });

  it("retains oversized input and gives an actionable error", () => {
    render(<Composer {...baseProps} />);
    const textarea = screen.getByRole("textbox");
    const prompt = "x".repeat(MAX_MESSAGE_CHARS + 1);
    fireEvent.change(textarea, { target: { value: prompt } });
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).not.toHaveBeenCalled();
    expect(textarea).toHaveValue(prompt);
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Shorten it"));
  });

  it("counts team instructions in the submitted request", () => {
    render(<Composer {...baseProps} deskMode />);
    const prompt = "x".repeat(MAX_MESSAGE_CHARS - DESK_PROMPT_PREFIX.length + 1);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: prompt } });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveValue(prompt);
  });

  it.each([
    ["ar", "مكتب الأبحاث"],
    ["fa", "میز پژوهش"],
  ])("updates the active Desk chip and document direction in %s", async (language, title) => {
    render(<Composer {...baseProps} deskMode />);
    expect(screen.getByText("Desk")).toBeVisible();

    try {
      await act(async () => { await i18n.changeLanguage(language); });
      expect(await screen.findByText(title)).toBeVisible();
      expect(document.documentElement).toHaveAttribute("dir", "rtl");
    } finally {
      await act(async () => { await i18n.changeLanguage("en"); });
    }
  });

  it("accepts the exact Unicode code point boundary", () => {
    render(<Composer {...baseProps} />);
    const prompt = "📈".repeat(MAX_MESSAGE_CHARS);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: prompt } });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).toHaveBeenCalledWith(prompt, []);
  });

  beforeAll(async () => {
    await i18n.changeLanguage("en");
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.uploadFile).mockImplementation(async (file: File) => ({
      status: "ok",
      filename: file.name,
      file_path: `uploads/${file.name}`,
    }));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("does not submit Enter during composition or immediately after compositionend", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 30, 12));
    render(<Composer {...baseProps} />);
    const textarea = screen.getByRole("textbox");

    fireEvent.change(textarea, { target: { value: "你好" } });
    fireEvent.compositionStart(textarea);
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).not.toHaveBeenCalled();

    fireEvent.compositionEnd(textarea);
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).not.toHaveBeenCalled();

    vi.advanceTimersByTime(81);
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).toHaveBeenCalledTimes(1);
    expect(baseProps.onSubmit).toHaveBeenCalledWith("你好", []);
  });

  it("inherits the page direction for hints and follows the draft while typing", async () => {
    const user = userEvent.setup();
    render(<div dir="rtl"><Composer {...baseProps} /></div>);
    const field = screen.getByRole("textbox");
    expect(field).not.toHaveAttribute("dir");
    await user.type(field, "AAPL");
    expect(field).toHaveAttribute("dir", "auto");
    await user.clear(field);
    expect(field).not.toHaveAttribute("dir");
  });

  it("keeps composer keystrokes inside the composer render boundary", async () => {
    let messageListRenderCount = 0;
    const MessageListProbe = memo(function MessageListProbe() {
      messageListRenderCount += 1;
      return <div>message list</div>;
    });
    const user = userEvent.setup();

    render(
      <>
        <MessageListProbe />
        <Composer {...baseProps} />
      </>,
    );
    expect(messageListRenderCount).toBe(1);

    await user.type(screen.getByRole("textbox"), "local composer state");

    expect(messageListRenderCount).toBe(1);
  });

  it("uploads multiple dropped files and submits them together", async () => {
    const user = userEvent.setup();
    const { container } = render(<Composer {...baseProps} />);
    const form = container.querySelector("form");
    expect(form).not.toBeNull();
    const files = [
      new File(["trade,date"], "trades.csv", { type: "text/csv" }),
      new File(["chart"], "chart.png", { type: "image/png" }),
    ];

    fireEvent.drop(form!, {
      dataTransfer: { files, types: ["Files"] },
    });

    await waitFor(() => expect(api.uploadFile).toHaveBeenCalledTimes(2));
    expect(screen.getByText("trades.csv")).toBeInTheDocument();
    expect(screen.getByText("chart.png")).toBeInTheDocument();

    await user.type(screen.getByRole("textbox"), "Compare these files");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(baseProps.onSubmit).toHaveBeenCalledWith("Compare these files", [
      { filename: "trades.csv", filePath: "uploads/trades.csv" },
      { filename: "chart.png", filePath: "uploads/chart.png" },
    ]);
  });

  it("uploads an image pasted from the clipboard and allows attachment-only submit", async () => {
    const user = userEvent.setup();
    render(<Composer {...baseProps} />);
    const textarea = screen.getByRole("textbox");
    const image = new File(["pixels"], "clipboard.png", { type: "image/png" });

    fireEvent.paste(textarea, {
      clipboardData: { files: [image] },
    });

    await screen.findByText("clipboard.png");
    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(baseProps.onSubmit).toHaveBeenCalledWith("", [
      { filename: "clipboard.png", filePath: "uploads/clipboard.png" },
    ]);
  });

  it("shows a drop target while files are dragged over the composer", () => {
    const { container } = render(<Composer {...baseProps} />);
    const form = container.querySelector("form");
    fireEvent.dragEnter(form!, {
      dataTransfer: { files: [], types: ["Files"] },
    });
    expect(screen.getByText("Drop files here")).toBeInTheDocument();
  });

  it("caps one composer turn at five attachments", async () => {
    const { container } = render(<Composer {...baseProps} />);
    const files = Array.from(
      { length: 6 },
      (_, index) => new File([String(index)], `file-${index}.txt`, { type: "text/plain" }),
    );
    fireEvent.drop(container.querySelector("form")!, {
      dataTransfer: { files, types: ["Files"] },
    });
    await waitFor(() => expect(api.uploadFile).toHaveBeenCalledTimes(5));
    expect(screen.queryByText("file-5.txt")).not.toBeInTheDocument();
  });
});

it("uses the result kind for the follow-up hint", () => {
  const { rerender } = render(<Composer {...baseProps} hasCompletedTurn />);
  expect(screen.getByRole("textbox")).toHaveAttribute("placeholder", "Ask a follow-up question…");
  rerender(<Composer {...baseProps} hasCompletedTurn hasBacktestResult />);
  expect(screen.getByRole("textbox")).toHaveAttribute("placeholder", "Ask about this backtest…");
});

it("names the control for leaving Desk mode", () => {
  const close = vi.fn();
  render(<Composer {...baseProps} deskMode onCancelDesk={close} />);
  fireEvent.click(screen.getByRole("button", { name: "Close Desk mode" }));
  expect(close).toHaveBeenCalledOnce();
  expect(screen.getByRole("textbox")).toHaveFocus();
});

it("returns to the draft after closing goal mode", () => {
  const close = vi.fn();
  render(<Composer {...baseProps} goalComposerActive onCancelGoal={close} />);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("agent.cancelGoal") }));
  expect(close).toHaveBeenCalledOnce();
  expect(screen.getByRole("textbox")).toHaveFocus();
});

describe("Composer draft integrity", () => {
  const file = (name: string) => new File(["day,price"], name);
  const drop = (...names: string[]) => fireEvent.drop(screen.getByRole("textbox").closest("form")!, {
    dataTransfer: { files: names.map(file), types: ["Files"] },
  });
  const upload = async (file: File) => ({
    status: "ok", filename: file.name, file_path: "uploads/" + file.name,
  });
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.uploadFile).mockImplementation(upload);
  });

  it("retains files and the edited input after a failed preflight and suppresses duplicate sends", async () => {
    let release!: (ok: false) => void;
    const onSubmit = vi.fn().mockReturnValueOnce(new Promise<false>(resolve => { release = resolve; }));
    render(<Composer {...baseProps} onSubmit={onSubmit} />);
    drop("prices.csv");
    const send = screen.getByRole("button", {name: "Send message"});
    await waitFor(() => expect(send).toBeEnabled());
    const input = screen.getByRole("textbox");
    fireEvent.change(input, {target: {value:"Check"}});
    fireEvent.click(send);
    fireEvent.submit(input.closest("form")!);
    expect(onSubmit).toHaveBeenCalledOnce();
    await act(async () => release(false));
    expect(input).toHaveValue("Check");
    expect(screen.getByText("prices.csv")).toBeVisible();
    fireEvent.change(input, {target: {value:"Check again"}});
    fireEvent.click(send);
    await waitFor(() => expect(input).toHaveValue(""));
    expect(onSubmit).toHaveBeenLastCalledWith("Check again", [{filename:"prices.csv",filePath:"uploads/prices.csv"}]);
    expect(screen.queryByText("prices.csv")).toBeNull();
  });

  it("blocks partial sends, retries just one failed file and keeps original order", async () => {
    vi.mocked(api.uploadFile).mockRejectedValueOnce(new Error("offline"));
    render(<Composer {...baseProps} />);
    drop("a.csv", "b.csv");
    expect(await screen.findByRole("alert")).toHaveTextContent(i18n.t("agent.uploadFileFailed"));
    expect(screen.getByRole("alert")).not.toHaveTextContent("offline");
    const send = screen.getByRole("button", { name:"Send message" });
    expect(send).toBeDisabled();
    fireEvent.click(screen.getByRole("button", {name:/Try again.*a.csv/}));
    await waitFor(() => expect(send).toBeEnabled());
    expect(vi.mocked(api.uploadFile).mock.calls.map(([file]) => file.name)).toEqual(["a.csv","b.csv","a.csv"]);
    await userEvent.click(send);
    expect(baseProps.onSubmit).toHaveBeenCalledWith("", ["a.csv","b.csv"].map(filename => ({filename,filePath:"uploads/"+filename})));
  });

  it("isolates finished drafts and aborts uploads on thread changes, even if the response arrives late", async () => {
    const {rerender} = render(<Composer {...baseProps} sessionKey="A" />);
    fireEvent.change(screen.getByRole("textbox"), {target:{value:"A only"}});
    drop("done.csv");
    await waitFor(() => expect(screen.getByRole("button", { name:"Send message" })).toBeEnabled());
    let finish!: () => void;
    vi.mocked(api.uploadFile).mockImplementationOnce(async file => {
      await new Promise<void>(resolve => {finish=resolve;});
      return upload(file);
    });
    drop("late.csv");
    rerender(<Composer {...baseProps} sessionKey="B" />);
    expect(vi.mocked(api.uploadFile).mock.calls[1][1]?.aborted).toBe(true);
    await act(async () => finish());
    expect(screen.getByRole("textbox")).toHaveValue("");
    expect(screen.queryByText(/\.csv/)).toBeNull();
    rerender(<Composer {...baseProps} sessionKey="A" />);
    expect(screen.getByRole("textbox")).toHaveValue("A only");
    expect(screen.getByText("done.csv")).toBeVisible();
    expect(screen.queryByText("late.csv")).toBeNull();
  });

  it("navigates the action menu without a pointer, skipping unavailable items", async () => {
    render(<Composer {...baseProps} />);
    drop("data.csv");
    const trigger = screen.getByTitle(i18n.t("agent.moreOptions"));
    await waitFor(() => expect(trigger).toBeEnabled());
    fireEvent.click(trigger);
    const items = screen.getAllByRole("menuitem");
    expect(items[0]).toHaveFocus();
    expect(items[1]).toBeDisabled();
    fireEvent.keyDown(items[0], {key:"ArrowDown"});
    expect(items[2]).toHaveFocus();
    fireEvent.keyDown(items[2], {key:"Escape"});
    expect(trigger).toHaveFocus();
  });
});

it.each([false, undefined])("preserves only rejected drafts when switching during preflight (%s)", async accepted => {
  let finish!: () => void;
  const onSubmit = () => new Promise<false | void>(resolve => { finish = () => resolve(accepted); });
  const view = (sessionKey: string) => <Composer {...baseProps} onSubmit={onSubmit} sessionKey={sessionKey} />;
  const { rerender } = render(view("A"));
  const input = screen.getByRole("textbox");
  fireEvent.change(input, {target:{value:"Draft A"}});
  fireEvent.submit(input.closest("form")!);
  rerender(view("B"));
  fireEvent.change(input, {target:{value:"Draft B"}});
  await act(async () => finish());
  expect(input).toHaveValue("Draft B");
  rerender(view("A"));
  expect(input).toHaveValue(accepted === false ? "Draft A" : "");
});

it("keeps a research handoff editable across strict mounting without sending", () => {
  baseProps.onSubmit.mockClear();
  const form = () => <StrictMode><Composer {...baseProps} initialDraft="Compare A and B" /></StrictMode>;
  const { rerender } = render(form());
  const input = screen.getByRole("textbox");
  expect(input).toHaveValue("Compare A and B");
  fireEvent.change(input, { target: { value: "Compare drawdown" } });
  rerender(form());
  expect(input).toHaveValue("Compare drawdown");
  expect(baseProps.onSubmit).not.toHaveBeenCalled();
});

it("keeps new-chat and research handoff drafts separate across page unmounts", () => {
  const view = (page: "new" | "report" | "handoff") => <StrictMode><ComposerDrafts>
    {page !== "report" && <Composer {...baseProps}
      sessionKey={page === "handoff" ? "handoff:entry" : ""}
      initialDraft={page === "handoff" ? "Investigate SPY" : undefined} />}
  </ComposerDrafts></StrictMode>;
  const { rerender, unmount } = render(view("new"));
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "My original question" } });
  rerender(view("report"));
  rerender(view("handoff"));
  expect(screen.getByRole("textbox")).toHaveValue("Investigate SPY");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Compare SPY and QQQ" } });
  rerender(view("report"));
  rerender(view("new"));
  expect(screen.getByRole("textbox")).toHaveValue("My original question");
  rerender(view("handoff"));
  expect(screen.getByRole("textbox")).toHaveValue("Compare SPY and QQQ");
  unmount();
  render(view("new"));
  expect(screen.getByRole("textbox")).toHaveValue("");
});

it("hides a submitted draft while its bubble is visible and restores it on rejection", async () => {
  let finish!: (ok: boolean) => void;
  const onSubmit = () => new Promise<boolean>(resolve => { finish = resolve; });
  const { rerender } = render(<Composer {...baseProps} onSubmit={onSubmit} />);
  const field = screen.getByLabelText(i18n.t("agent.messageInputLabel")) as HTMLTextAreaElement;
  fireEvent.change(field, { target: { value: "Compare two funds" } });
  fireEvent.keyDown(field, { key: "Enter" });
  rerender(<Composer {...baseProps} onSubmit={onSubmit} streaming />);
  expect(field.value).toBe("");
  await act(async () => finish(false));
  expect(field.value).toBe("Compare two funds");
});

it("swaps untouched examples and preserves edited draft text", () => {
  const ref = createRef<ComposerHandle>();
  render(<Composer {...baseProps} ref={ref} />);
  const input = screen.getByRole("textbox");
  fireEvent.change(input, {target: {value: "My draft"}});
  act(() => ref.current?.fill("First", "example"));
  act(() => ref.current?.fill("Second", "example"));
  expect(input).toHaveValue("My draft\n\nSecond");
  fireEvent.change(input, {target: {value: "My draft\n\nEdited"}});
  act(() => ref.current?.fill("Third", "example"));
  expect(input).toHaveValue("My draft\n\nEdited\n\nThird");
});

describe("chat dictation", () => {
  const mic = () => screen.getByRole("button", { name: i18n.t("home.dictate") });
  const ready = () => screen.findByRole("button", { name: i18n.t("home.stopVoice") });
  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal("navigator", Object.create(navigator, { userAgent: { value: navigator.userAgent }, mediaDevices: { value: {
      getUserMedia: async () => ({ getTracks: () => [] }),
    } } }));
    vi.stubGlobal("MediaRecorder", class {
      state = "recording";
      onstop?: () => void;
      start() {}
      stop() { this.onstop?.(); }
    });
    vi.stubGlobal("Blob", class { async arrayBuffer() { return new ArrayBuffer(0); } });
    vi.stubGlobal("OfflineAudioContext", class {
      async decodeAudioData() { return { getChannelData: () => new Float32Array(6400) }; }
    });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("appends to edits made during capture, preserves a strategy and never auto-sends", async () => {
    vi.mocked(api.transcribeVoice).mockResolvedValueOnce({ text: "Compare them." });
    const onSubmit = vi.fn();
    render(<Composer {...baseProps} onSubmit={onSubmit} paperLabel="ABC" initialDraft={'Start · run_id="abc"'}/>);
    fireEvent.click(mic());
    const stop = await ready();
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "Updated" } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.click(stop);
    await waitFor(() => expect(input).toHaveValue("Updated\nCompare them."));
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith('Updated\nCompare them. · run_id="abc"', []));
  });

  it("keeps uploaded files with the dictated draft until explicit submission", async () => {
    vi.mocked(api.transcribeVoice).mockResolvedValueOnce({ text: "Review the trades." });
    vi.mocked(api.uploadFile).mockResolvedValueOnce({ status: "ok", filename: "orders.csv", file_path: "uploads/orders.csv" });
    const onSubmit = vi.fn();
    const { container } = render(<Composer {...baseProps} onSubmit={onSubmit}/>);
    fireEvent.drop(container.querySelector("form")!, {
      dataTransfer: { files: [new File(["ticker"], "orders.csv")], types: ["Files"] },
    });
    await screen.findByText("orders.csv");
    fireEvent.click(mic());
    fireEvent.click(await ready());
    await screen.findByDisplayValue("Review the trades.");
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Send message" }));
    expect(onSubmit).toHaveBeenCalledWith("Review the trades.", [{ filename: "orders.csv", filePath: "uploads/orders.csv" }]);
  });

  it("ignores a late transcript after a session change and discards cancelled audio", async () => {
    let finish!: (result: { text: string }) => void;
    vi.mocked(api.transcribeVoice).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
    const view = render(<Composer {...baseProps} sessionKey="first"/>);
    fireEvent.click(mic());
    fireEvent.click(await ready());
    await waitFor(() => expect(api.transcribeVoice).toHaveBeenCalledOnce());
    view.rerender(<Composer {...baseProps} sessionKey="second" initialDraft="Keep"/>);
    expect(vi.mocked(api.transcribeVoice).mock.calls[0][2].aborted).toBe(true);
    await act(async () => finish({ text: "stale" }));
    fireEvent.click(mic());
    await ready();
    fireEvent.click(screen.getByRole("button", { name: i18n.t("layout.cancel") }));
    expect(screen.getByRole("textbox")).toHaveValue("Keep");
    expect(api.transcribeVoice).toHaveBeenCalledOnce();
  });
});
