import { useId } from "react";

type Shape = "schedule" | "compare" | "portfolio" | "document";

export function ResearchObject({ shape }: { shape: Shape }) {
  const id = useId();
  const paper = `url(#${id})`;
  const ink = "#48433f";
  const orange = "#ec762f";
  return (
    <svg aria-hidden="true" className="mx-auto mb-3 block h-auto w-20 max-w-full" viewBox="0 0 100 88" fill="none">
      <defs>
        <linearGradient id={id} x2=".5" y2="1">
          <stop stopColor="#fffdf7" /><stop offset="1" stopColor="#ded6cb" />
        </linearGradient>
      </defs>
      <ellipse cx="50" cy="78" rx="32" ry="3" fill={ink} opacity=".12" />
      {shape === "schedule" && <g transform="rotate(-7 50 44)">
        <rect x="16" y="13" width="69" height="58" rx="9" fill={paper} stroke="#bcb2a5" />
        <path d="M16 31v-8q0-10 10-10h49q10 0 10 10v8Z" fill={orange} />
        <path d="M32 9v11M68 9v11" stroke={ink} strokeWidth="6" strokeLinecap="round" />
        {[0,1,2,3,4,5].map(i => <rect key={i} x={25+i%3*12} y={39+Math.floor(i/3)*13} width="6" height="6" rx="1.5" fill={ink} />)}
        <circle cx="73" cy="58" r="19" fill={ink} stroke="#fff6ea" strokeWidth="2" />
        <path d="M73 47v11l8 5" stroke="white" strokeWidth="3" strokeLinecap="round" />
      </g>}
      {shape === "compare" && [0,1].map(i => (
        <g key={i} transform={i ? "translate(38 19) rotate(9 24 27)" : "translate(12 9) rotate(-10 24 27)"}>
          <rect width="50" height="57" rx="7" fill={i ? ink : paper} stroke="#bcb2a5" />
          <path d="M8 10h17M8 17h30" stroke={i ? "#e8dfd5" : ink} strokeWidth="2.5" strokeLinecap="round" />
          <path d={i ? "M7 44l10-9 8 4 17-14" : "M7 31l9 9 11-7 15 11"} stroke={i ? orange : ink} strokeWidth="4" strokeLinejoin="round" />
        </g>
      ))}
      {shape === "portfolio" && <g>
        <path d="M9 38v15a40 24 0 0 0 80 0V38Z" fill={ink} />
        <path d="M49 38H89A40 24 0 1 1 49 14Z" fill={paper} stroke="#bcb2a5" />
        <path d="M55 27H94V36H55Z" fill="#ac4d22" />
        <path d="M55 27V4A39 23 0 0 1 94 27Z" fill={orange} />
      </g>}
      {shape === "document" && <g transform="rotate(-12 50 44)">
        <rect x="19" y="6" width="48" height="61" rx="6" fill={ink} />
        <rect x="29" y="12" width="48" height="61" rx="6" fill={paper} stroke="#bcb2a5" />
        <rect x="37" y="23" width="20" height="6" rx="2" fill={orange} />
        <path d="M38 39h30M38 47h30M38 55h20" stroke={ink} strokeWidth="3" strokeLinecap="round" />
      </g>}
    </svg>
  );
}
