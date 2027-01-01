// Keep the exact editable attachment in the message. Only collapse the suffix
// used by the paper-account links, never arbitrary JSON in ordinary prompts.
export function paperContext(text: string) {
  const at = text.lastIndexOf(" · ");
  if (at < 1) return "";
  const ref = text.slice(at + 3);
  return /^(?:run_id="[^"\n]+"|id=[\w-]+|\{"(?:strategy_ref|source_id|snapshot_id)":.*\})$/.test(ref)
    ? text.slice(at) : "";
}
