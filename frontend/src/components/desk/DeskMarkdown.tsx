import ReactMarkdown, { type Components, type Options } from "react-markdown";
import remarkGfm from "remark-gfm";

interface Props {
  children: string;
  link?: Components["a"];
  remarkPlugins?: NonNullable<Options["remarkPlugins"]>;
}

export function DeskMarkdown({ children, link, remarkPlugins = [] }: Props) {
  return <ReactMarkdown remarkPlugins={[remarkGfm, ...remarkPlugins]} skipHtml
    components={{
      a: link ?? (({ href, children }) => <a href={href} rel="noreferrer">{children}</a>),
      img: ({ alt }) => <span>{alt}</span>,
    }}>{children}</ReactMarkdown>;
}
