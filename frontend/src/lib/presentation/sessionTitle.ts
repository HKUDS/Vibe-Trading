/** Older scheduled runs stored the job identifier as the conversation title. */
export function sessionTitle(title: string | null | undefined, scheduled: string) {
  return /^scheduled-research:[0-9a-f-]{36}$/.test(title || "") ? scheduled : title;
}
