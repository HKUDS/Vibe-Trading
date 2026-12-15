import { prependUploadedAttachments, type UploadedAttachment } from "@/lib/attachments";

// Match the backend interactive and goal request schemas.
export const MAX_MESSAGE_CHARS = 100_000;
export const MAX_GOAL_CHARS = 5_000;
export const DESK_PROMPT_PREFIX = "[Desk mode] Use run_desk to assemble the most suitable specialist team for this task.\n\n";
const LEGACY_PROMPT_PREFIX =
  "[Swarm Team Mode] Use the swarm tool to assemble the best specialist team for this task. Auto-select the most appropriate preset.\n\n";

export function deskPromptPrefix(content: string): string | undefined {
  return [DESK_PROMPT_PREFIX, LEGACY_PROMPT_PREFIX].find((prefix) => content.startsWith(prefix));
}

export function buildChatPrompt(prompt: string, attachments: UploadedAttachment[], desk: boolean): string {
  return prependUploadedAttachments(desk ? `${DESK_PROMPT_PREFIX}${prompt}` : prompt, attachments);
}

/** Python validates Unicode code points; JS string.length counts UTF-16 units. */
export function promptExceedsLimit(prompt: string, limit: number): boolean {
  let count = 0;
  for (const _character of prompt) {
    if (++count > limit) return true;
  }
  return false;
}
