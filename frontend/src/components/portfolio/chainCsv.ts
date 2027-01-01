import type { Data } from "../projects/researchInputs";
export function chainCsv(text: string) {
  const [first, ...lines] = text.trim().split(/\r?\n/);
  const fields = first.split(",").map((v) => v.trim());
  if (
    !lines.length ||
    text.includes('"') ||
    new Set(fields).size !== fields.length ||
    !"at spot contract expiry kind strike multiplier delivery listed received bid ask"
      .split(" ")
      .every((k) => fields.includes(k))
  )
    throw Error(first);
  const marks = new Map<string, { at: string; spot: number; quotes: Data[] }>();
  for (const line of lines) {
    const cells = line.split(",");
    if (cells.length !== fields.length) throw Error(line);
    const { at, spot, ...other } = Object.fromEntries(fields.map((k, i) => [k, cells[i].trim()]));
    const m = marks.get(at) ?? { at, spot: Number(spot), quotes: [] as Data[] };
    if (!(m.spot > 0) || m.spot !== Number(spot)) throw Error(line);
    const q: Data = { ...other };
    for (const name of ["strike", "multiplier", "bid", "ask", "iv"]) {
      if (!other[name]) delete q[name];
      else if (Number.isFinite(Number(other[name]))) q[name] = Number(other[name]);
      else throw Error(line);
    }
    m.quotes.push(q);
    marks.set(at, m);
  }
  return [...marks.values()];
}
