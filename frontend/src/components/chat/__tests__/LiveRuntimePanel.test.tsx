import { render, screen } from "@testing-library/react";
import { LiveActionChip } from "../LiveRuntimePanel";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));
vi.mock("../AgentAvatar", () => ({ AgentAvatar: () => null }));

it.each([
  ["order_submit_unconfirmed", "agent.submitUnconfirmed"],
  ["order_cancel_unconfirmed", "agent.cancelUnconfirmed"],
  ["order_rejected", "order rejected"],
])("distinguishes %s in the live audit", (kind, label) => {
  render(<LiveActionChip action={{ kind, outcome: "error" }} />);
  expect(screen.getByText(label)).toBeInTheDocument();
});
