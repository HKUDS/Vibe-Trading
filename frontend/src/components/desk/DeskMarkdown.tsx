import ReactMarkdown, { type Components, type Options } from "react-markdown";
import remarkGfm from "remark-gfm";

interface Props {
  children: string;
  link?: Components["a"];
  blockquote?: Components["blockquote"];
  rehypePlugins?: Options["rehypePlugins"];
  strong?: Components["strong"];
  remarkPlugins?: NonNullable<Options["remarkPlugins"]>;
}

export function DeskMarkdown({ children, link, strong, blockquote, rehypePlugins, remarkPlugins = [] }: Props) {
  return <ReactMarkdown rehypePlugins={rehypePlugins} remarkPlugins={[remarkGfm, ...remarkPlugins]} skipHtml
    components={{
      a: link ?? (({ href, children }) => <a href={href} rel="noreferrer">{children}</a>),
      img: ({ alt }) => <span>{alt}</span>,
      ...(blockquote ? { blockquote } : {}),
      ...(strong ? { strong } : {}),
    }}>{children}</ReactMarkdown>;
}
