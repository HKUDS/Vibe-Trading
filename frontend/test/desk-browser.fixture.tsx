import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { basename, join, resolve } from "node:path";
import { createMemoryRouter, RouterProvider } from "react-router";
import { Layout } from "@/components/layout/Layout";
import type { DeskDefinition } from "@/components/desk/types";
import i18n from "@/i18n";
import { ApiError } from "@/lib/api";
import { Desk } from "@/pages/Desk";
import { DeskEdit } from "@/pages/DeskEdit";

const { desk, userId, templateId, baseline } = vi.hoisted(() => {
  const userId = "user/browser-fixture";
  const templateId = "builtin/investment_committee";
  const baseline: DeskDefinition = {
    definition_id: userId, revision: 1, schema_version: 1,
    nodes: [
      { node_id: "collect", kind: "collect", position: { x: 0, y: 30 } },
      { node_id: "report", kind: "report", position: { x: 460, y: 30 } },
    ],
    edges: [{ source: "collect", target: "report" }],
  };
  const desk = {
    catalog: vi.fn(async () => ({ templates: [templateId], definitions: [userId] })),
    runs: vi.fn(async () => []),
    definition: vi.fn(async () => baseline),
    roles: vi.fn(async () => ({ cards: [], lenses: [], max_debate_rounds: 2 })),
    plan: vi.fn(async () => ({
      definition_id: templateId, revision: 1, schema_version: 1, as_of: null,
      variables: [{ name: "target", value_type: "instrument", default: "DEMO" }],
      data_requirements: [], budget: { tokens: 1000, requests: 25, seconds: 300 },
    })),
    validate: vi.fn(async () => ({ valid: true })),
    save: vi.fn(),
  };
  return { desk, userId, templateId, baseline };
});
vi.mock("@/lib/api", async (original) => ({
  ...await original<typeof import("@/lib/api")>(),
  api: { desk, listSessions: vi.fn(async () => []) },
}));

const out = process.env.DESK_BROWSER_FIXTURES;
if (!out) throw new Error("Set DESK_BROWSER_FIXTURES to a directory for offline browser snapshots.");
mkdirSync(out, { recursive: true });
const assets = resolve(process.env.DESK_BROWSER_DIST ?? "dist", "assets");
const styles = readdirSync(assets).filter((name) => /^(index|DeskEdit)-.*\.css$/.test(name));
if (!styles.some((name) => name.startsWith("index-"))) {
  throw new Error(`Build the frontend before rendering snapshots. Missing CSS in ${assets}.`);
}
const css = styles.map((name) => readFileSync(join(assets, name), "utf8")).join("\n").replace(/url\([^)]*\/fonts\/[^)]+\)/g, (url) => {
  const file = basename(url.replace(/["')]/g, ""));
  const font = readFileSync(resolve("public/fonts", file)).toString("base64");
  return `url(data:font/${file.split(".").pop()};base64,${font})`;
});

async function mount(path: string) {
  const router = createMemoryRouter([{
    element: <Layout />,
    children: [
      { path: "/desk", element: <Desk /> },
      { path: "/desk/edit", element: <DeskEdit /> },
    ],
  }], { initialEntries: [path] });
  return { ...render(<RouterProvider router={router} />), router };
}

function snapshot(name: string) {
  const { lang, dir } = document.documentElement;
  writeFileSync(join(out!, name + ".html"), `<!doctype html>
<html lang="${lang}" dir="${dir}" class="light"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; font-src data:">
<style>${css}\n*{transition:none!important;animation:none!important}</style>
</head><body>${document.body.innerHTML}</body></html>`);
}

it.each(["en", "ar", "fa"])("renders the real %s Desk plan with the shared sidebar", async (lang) => {
  await i18n.changeLanguage(lang);
  await waitFor(() => expect(i18n.resolvedLanguage).toBe(lang));
  const { container } = await mount(`/desk?definition=${encodeURIComponent(templateId)}`);
  await waitFor(() => expect(container.querySelector("#desk-plan")).toBeVisible());
  expect(screen.getByRole("heading", { name: i18n.t("desk.title"), level: 1 })).toBeVisible();
  fireEvent.change(container.querySelector('input[type="datetime-local"]')!, { target: { value: "2026-01-02T08:30" } });
  snapshot(`${lang}-light-desk`);
});

it("captures a blocked sidebar navigation and both version conflict actions", async () => {
  await i18n.changeLanguage("en");
  desk.save.mockRejectedValueOnce(new ApiError("Fixture revision mismatch", 409));
  const { router } = await mount(`/desk/edit?id=${encodeURIComponent(userId)}`);
  fireEvent.click(await screen.findByRole("button", { name: "Auto arrange" }));
  fireEvent.click(within(screen.getByRole("complementary")).getByRole("link", { name: "Desk" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(router.state.location.pathname).toBe("/desk/edit");
  snapshot("en-navigation-blocker");

  fireEvent.click(within(dialog).getByRole("button", { name: "Continue editing" }));
  const save = screen.getByRole("button", { name: "Save workflow" });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  await screen.findByRole("button", { name: "Load latest version (discard draft)" });
  const keep = screen.getByRole("button", { name: "Keep my draft based on the latest version" });
  snapshot("en-version-conflict");

  desk.definition.mockResolvedValueOnce({ ...baseline, revision: 2 });
  desk.save.mockResolvedValueOnce({ ...baseline, revision: 3 });
  await act(async () => fireEvent.click(keep));
  expect(desk.save.mock.calls[1][0].revision).toBe(2);
  expect(screen.getByText(/Revision 3/)).toBeVisible();
  expect(await screen.findByText("Workflow saved.")).toBeVisible();
});
