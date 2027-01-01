import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { api } from "@/lib/api";
import { useSessionsStore } from "@/stores/sessions";
import { ArchivedChats } from "../ArchivedChats";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: "en" } }) }));

it("shows archived conversations on demand, refreshes on remote changes and restores them", async () => {
  const chat = { session_id: "history", title: "Market notes", status: "archived" };
  const list = vi.spyOn(api, "listArchivedChats").mockResolvedValueOnce([]).mockResolvedValueOnce([chat]).mockResolvedValue([]);
  const restore = vi.spyOn(api, "archiveChat").mockResolvedValue({ status: "active" });
  vi.spyOn(api, "listSessions").mockResolvedValue([{ ...chat, status: "active" }]);
  render(<MemoryRouter><ArchivedChats /></MemoryRouter>);
  expect(list).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("settings.archivedChats"));
  await screen.findByText("settings.noArchivedChats");
  await useSessionsStore.getState().refresh();
  const link = await screen.findByRole("link", { name: "Market notes" });
  expect(link).toHaveAttribute("href", "/agent?session=history");
  fireEvent.click(screen.getByRole("button", { name: /Market notes/ }));
  await waitFor(() => expect(restore).toHaveBeenCalledWith("history", false));
  await screen.findByText("settings.noArchivedChats");
  expect(useSessionsStore.getState().has("history")).toBe(true);
});
