import { list, obj, type Data } from "../projects/researchInputs";
export const extensions = ["transfers", "income", "futures", "package"];
export function accountInputs(tab: string, base: Data, sample: boolean): Data {
  const now = "2026-09-08T15:00Z",
    then = "2026-09-08T15:01Z",
    date = "2026-09-08";
  const source = sample ? "Synthetic" : "";
  const symbol = sample ? "DEMO.US" : "";
  const stamp = sample ? now : "";
  const ticket = {
    account: "account_1",
    symbol,
    source,
    currency: "USD",
    quantity: 20,
    fee: 0,
    fx: 1,
    receipt: sample ? "tx" : "",
    day: sample ? date : "",
  };
  if (tab === "transfers")
    return {
      transfers: [
        {
          origin: ticket,
          destination: "account_2",
          reference: sample ? "move-1" : "",
          lot: sample ? "lot-A" : "",
          lot_quantity: 20,
          lot_cost: sample ? 2000 : null,
          ratio: 1,
          action_source: "",
          confirmed: false,
          received: [{ ...ticket, account: "account_2", receipt: sample ? "rx" : "", quantity: 12 }],
        },
      ],
    };
  if (tab === "income") {
    const plan = list(base.flows)[0],
      id = sample ? "distribution" : "";
    return {
      income: {
        account: plan?.account || "account_1",
        settled_usd: plan?.settled_usd ?? 0,
        reserved_usd: plan?.reserve_usd ?? 0,
        margin_usd: 0,
        as_of: sample ? "2026-12-28" : "",
        horizon: 30,
        events: [
          {
            event: id,
            kind: "dividend",
            symbol,
            source,
            ex: sample ? "2026-12-23" : "",
            pay: sample ? "2026-12-28" : "",
            status: "receivable",
            eligible: sample ? 100 : null,
            unit_amount: 1,
            currency: "USD",
          },
        ],
        receipts: [
          {
            event: id,
            source,
            receipt: sample ? "partial" : "",
            currency: "USD",
            amount: 60,
            at: sample ? "2026-12-28" : "",
            fx: 1,
          },
        ],
        periods: plan?.periods || [
          {
            id: sample ? "withdraw" : "",
            day: sample ? "2026-12-29" : "",
            amount_usd: -80,
            receipt: "",
            actual_day: "",
            actual_usd: null,
          },
        ],
      },
    };
  }
  if (tab === "futures") {
    const q = (contract: string, bid: number, at: string) => ({
      contract: sample ? contract : "",
      expiry: sample ? (contract === "ESU26" ? "2026-09-18" : "2026-12-18") : "",
      bid,
      ask: bid + 1,
      received: sample ? at : "",
      margin: 10000,
    });
    return {
      futures: {
        source,
        continuous: sample ? "ES" : "",
        currency: "USD",
        cash: 30000,
        stale_seconds: 20,
        rows: [
          {
            at: stamp,
            effective: stamp,
            contract: sample ? "ESU26" : "",
            target: 1,
            quotes: [q("ESU26", 5000, now)],
          },
          {
            at: sample ? then : "",
            effective: sample ? then : "",
            contract: sample ? "ESZ26" : "",
            target: 1,
            quotes: [q("ESU26", 5001, then), q("ESZ26", 5050, then)],
          },
        ],
      },
    };
  }
  const chain = obj(base.chain),
    marks = list(chain.marks);
  const q = (strike: number, bid: number, contract: string) => ({
    strike,
    bid,
    ask: bid + 0.1,
    contract: sample ? contract : "",
    kind: "call",
    multiplier: 100,
    listed: stamp,
    expiry: sample ? "2026-09-18" : "",
    received: stamp,
    delivery: "cash",
    venue: source,
    bid_size: sample ? 1 : 0,
    ask_size: sample ? 1 : 0,
  });
  const quotes = list(marks[0]?.quotes);
  return {
    package: {
      symbol: chain.symbol || symbol,
      source: chain.source || source,
      spot: marks[0]?.spot ?? 100,
      net_limit: 125,
      fee: 1,
      stale_seconds: 30,
      mode: "atomic",
      legs: [
        { venue: source, contract: quotes[0]?.contract || (sample ? "A" : ""), quantity: 1, limit: 3 },
        { venue: source, contract: quotes[1]?.contract || (sample ? "B" : ""), quantity: -1, limit: 0.9 },
      ],
      marks: marks.length
        ? marks.map((m) => ({
            at: m.at,
            quotes: list(m.quotes).map((v) => ({ ...v, venue: "", bid_size: 0, ask_size: 0 })),
          }))
        : [{ at: stamp, quotes: [q(100, 2, "A"), q(105, 1, "B")] }],
    },
  };
}
export function riskInputs(plan: Data, sample: boolean) {
  const weights = obj(plan.targets);
  const map = (value: (key: string) => string | number | null) =>
    Object.fromEntries(
      Object.keys(weights)
        .filter((k) => k !== "CASH")
        .map((k) => [k, value(k)]),
    );
  return {
    benchmark: sample ? "Synthetic" : "",
    source: sample ? "Synthetic" : "",
    as_of: sample ? "2026-12-23" : "",
    weights: sample
      ? { "US:DEMO": 0.1, "US:AAA": 0.2, "US:BBB": 0.1, "US:TEST": 0.2, CASH: 0.4 }
      : Object.fromEntries(Object.keys(weights).map((k) => [k, null])),
    sectors: map((k) => (sample ? (k === "US:DEMO" ? "A" : "B") : "")),
    sector_cap: 0.08,
    tracking_cap: 0.01,
    window: [-0.02, 0, 0.02].map((v, i) => ({
      day: sample ? "2026-12-2" + (i + 1) : "",
      returns: map((k) => (sample ? (k === "US:DEMO" ? v : 0) : null)),
    })),
  };
}
