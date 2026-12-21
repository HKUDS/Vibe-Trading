/** The trigger owns aria-expanded, including during keyboard navigation. */
export function FoldMark({ className = "" }: { className?: string }) {
  return <svg aria-hidden="true" className={"fold-mark " + className} width="16" height="16" viewBox="0 0 16 16" fill="none">
    <path d="M3.25 6 8 10.5 12.75 6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>;
}
