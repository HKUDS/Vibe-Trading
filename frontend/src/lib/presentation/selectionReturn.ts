/** Recover only a SelectionDraft whose route and attached data agree. */
export function selectionReturn(text: string): string | undefined {
  const start = Math.max(text.lastIndexOf("\n/runs/"), text.lastIndexOf("\n/run/"), text.lastIndexOf("\n/projects/"));
  if (start < 1) return;
  const end = text.indexOf("\n{", start);
  if (end < 0) return;
  const path = text.slice(start + 1, end);
  if (!/^\/(?:runs?|projects)\/[\w-]+\?/.test(path)) return;
  try {
    const data = JSON.parse(text.slice(end + 1));
    if (!data || typeof data !== "object") return;
    const [route, id] = path.slice(1).split("?")[0].split("/");
    if (route === "projects") {
      const { revision, cell } = data;
      const idea = new URLSearchParams(path.split("?")[1]).get("idea");
      if (!/^prj_\w+$/.test(id) || !idea || !/^idea_\w+$/.test(idea) ||
          !/^note_\w+_r\d+$/.test(revision) || !/^[a-f0-9]{64}$/.test(cell?.key)) return;
      if (path === "/projects/" + id + "?" + new URLSearchParams({ idea, revision, cell: cell.key })) return path;
    } else {
      const { run, report, start, end, rows } = data;
      if (id !== run || !/^[a-f0-9]{64}$/.test(report) || !Array.isArray(rows) ||
          ![start, end].every(d => /^\d{4}-\d{2}-\d{2}$/.test(d)) ||
          rows[0]?.at !== start || rows[rows.length - 1]?.at !== end) return;
      if (path === "/" + route + "/" + run + "?" +
          new URLSearchParams({ view: "tearsheet", report_sha256: report, start, end })) return path;
    }
  } catch {
    // Edited prompts are ordinary chat messages.
  }
}
