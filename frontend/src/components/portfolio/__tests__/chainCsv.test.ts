import { chainCsv } from "../chainCsv";
const head = "at,spot,contract,expiry,kind,strike,multiplier,delivery,listed,received,bid,ask,iv";
const row = "2026-09-08T15:00Z,100,C,2026-10-16,call,100,100,cash,2026-09-04T15:00Z,2026-09-08T15:00Z,1,,.3";
it("groups one observation without inferring a missing ask", () => {
  const result = chainCsv([head, row, row.replace(",C,", ",D,")].join("\n"));
  expect(result[0].quotes).toHaveLength(2);
  expect(result[0].quotes[0].ask).toBeUndefined();
  expect(() => chainCsv([head, row, row.replace(",100,", ",101,")].join("\n"))).toThrow();
});
