import { useEffect, useRef, useState } from "react";
import { paperApi, type PaperSummary } from "@/lib/api";
import { type Data } from "../projects/researchInputs";
import { useLabels } from "./ReviewLedger";

export function markTemplate(a: Awaited<ReturnType<typeof paperApi.get>>): Data {
  const prices = Object.fromEntries(a.positions.map((p) => [p.symbol, null]));
  const rates: Data = { USD: 1 };
  for (const k of [a.base_currency, ...Object.keys(a.cash)]) if (k !== "USD") rates[k] = null;
  return { paper_account: a.id, paper_marks: { at: "", source: "", prices, rates } };
}

export function withoutPaper(form: Data) {
  const next = { ...form };
  delete next.paper_account;
  delete next.paper_marks;
  delete next.snapshot_id;
  return next;
}

export function PaperPicker({ form, change, fail }: {
  form: Data; change: (d: Data) => void; fail: (s: string) => void;
}) {
  const label = useLabels();
  const [accounts, setAccounts] = useState<PaperSummary[]>([]);
  const request = useRef(0);
  useEffect(() => {
    let live = true;
    paperApi.list().then((rows) => { if (live) setAccounts(rows); }).catch(() => {});
    return () => { live = false; request.current++; };
  }, []);
  useEffect(() => { request.current++; }, [form]);
  if (!accounts.length && !form.paper_account) return null;
  return (
    <div className="flex flex-wrap gap-2 text-sm">
      <select className="max-w-full rounded border bg-background p-1"
        aria-label={label("paperBook")} value={String(form.paper_account || "")}
        onChange={async (event) => {
          const id = event.target.value;
          const ticket = ++request.current;
          const next = withoutPaper(form);
          if ("disclosures" in next) next.disclosures = [];
          if (!id) return change(next);
          try {
            const account = await paperApi.get(id);
            if (ticket === request.current && account.id === id) change({ ...next, ...markTemplate(account) });
          } catch (error) {
            if (ticket === request.current) fail(String(error));
          }
        }}>
        <option value="">{label("paperBook")}</option>
        {accounts.map((a) => <option key={a.id} value={a.id}>Paper · {a.label} · {a.base_currency}</option>)}
      </select>
    </div>
  );
}
