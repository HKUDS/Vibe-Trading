import { createRef } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConversationTimeline } from "../ConversationTimeline";
import type { AgentMessage } from "@/types/agent";

describe("ConversationTimeline", () => {
  it("caps the minimap at the 40 most recent user messages", async () => {
    const messages: AgentMessage[] = Array.from({ length: 50 }, (_, index) => ({
      id: `message-${index}`,
      type: "user",
      content: `Prompt ${index}`,
      timestamp: index,
    }));
    const containerRef = createRef<HTMLDivElement>();

    const onJump = vi.fn();
    render(
      <>
        <div ref={containerRef} />
        <ConversationTimeline messages={messages} containerRef={containerRef} onJump={onJump} />
      </>,
    );

    expect(screen.getAllByRole("button")).toHaveLength(40);
    expect(screen.queryByTitle("Prompt 9")).not.toBeInTheDocument();
    expect(screen.getByTitle("Prompt 10")).toBeInTheDocument();
    expect(screen.getByTitle("Prompt 49")).toBeInTheDocument();
    fireEvent.click(screen.getByTitle("Prompt 10"));
    expect(onJump).toHaveBeenCalledWith(10);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Prompt 10" })).toHaveAttribute(
        "aria-current",
        "true",
      );
    });
    expect(screen.getByRole("button", { name: "Prompt 49" })).not.toHaveAttribute(
      "aria-current",
    );
  });
});
