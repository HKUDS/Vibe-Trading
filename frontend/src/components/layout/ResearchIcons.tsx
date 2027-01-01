import type { SVGProps } from "react";

// All navigation glyphs share the 24-unit Lucide grid. The second stroke
// stays legible at rail size and can respond to selection independently.
function Glyph({ children, ...props }: SVGProps<SVGSVGElement>) {
  return <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor"
    strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round" aria-hidden {...props}>{children}</svg>;
}

export function ResearchChat(props: SVGProps<SVGSVGElement>) {
  return <Glyph {...props}>
    <path d="M7 18 3 21V7a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3Z" />
    <path className="glyph-detail" d="m7 13 3-3 3 2 4-4" />
  </Glyph>;
}

export function DeskIcon(props: SVGProps<SVGSVGElement>) {
  return <Glyph {...props}>
    <rect x="3" y="4" width="18" height="16" rx="3" />
    <path d="M10 4v16m0-8h11" />
    <path className="glyph-detail" d="M6.5 8v3m7 5h3" />
  </Glyph>;
}

export function ReportIcon(props: SVGProps<SVGSVGElement>) {
  return <Glyph {...props}>
    <path d="M5 5a2 2 0 0 1 2-2h7l5 5v11a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2ZM14 3v5h5" />
    <path className="glyph-detail" d="M9 16v-3m3 3v-6m3 6v-4" />
  </Glyph>;
}

export function PaperIcon(props: SVGProps<SVGSVGElement>) {
  return <Glyph {...props}>
    <path d="M20 9a8.5 8.5 0 1 0 0 6M20 4v5h-5" />
    <path className="glyph-detail" d="m10 9 5 3-5 3Z" fill="currentColor" strokeWidth="1.3" />
  </Glyph>;
}

export function PayoffIcon(props: SVGProps<SVGSVGElement>) {
  return <Glyph {...props}>
    <path d="M3 4v16h18" />
    <path d="M7 12h13" strokeDasharray="1 3" opacity=".6" />
    <path className="glyph-detail" d="M7 16h5l9-11" />
  </Glyph>;
}

export function CorrelationIcon(props: SVGProps<SVGSVGElement>) {
  return <Glyph {...props} stroke="none" fill="currentColor">
    <path className="glyph-detail" d="M3 3h5v5H3zm6.5 6.5h5v5h-5zM16 16h5v5h-5z" />
    <path opacity=".6" d="M9.5 3h5v5h-5zM3 9.5h5v5H3zM16 9.5h5v5h-5zM9.5 16h5v5h-5z" />
    <path opacity=".3" d="M16 3h5v5h-5zM3 16h5v5H3z" />
  </Glyph>;
}
