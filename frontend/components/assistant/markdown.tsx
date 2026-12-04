"use client";

import Link from "next/link";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * The assistant's answers. In-app paths ("/players/...") become client-side links; anything
 * else opens in a new tab. Raw HTML in the model's output is not rendered (react-markdown
 * escapes it by default), so an answer can never inject markup into the page.
 */
const components: Components = {
  a({ href, children }) {
    if (href?.startsWith("/") && !href.startsWith("//"))
      return (
        <Link href={href} className="text-link underline underline-offset-2">
          {children}
        </Link>
      );
    return (
      <a
        href={href}
        target="_blank"
        rel="noopener noreferrer nofollow"
        className="text-link underline underline-offset-2"
      >
        {children}
      </a>
    );
  },
  table({ children }) {
    return (
      <div className="my-3 overflow-x-auto rounded-[2px] border border-line">
        <table className="w-full text-left text-sm">{children}</table>
      </div>
    );
  },
  thead({ children }) {
    return (
      <thead className="border-b border-line bg-surface-2/60 text-xs uppercase">
        {children}
      </thead>
    );
  },
  th({ children }) {
    return <th className="px-3 py-1.5 font-semibold">{children}</th>;
  },
  td({ children }) {
    return (
      <td className="border-t border-line-soft px-3 py-1.5 align-top">
        {children}
      </td>
    );
  },
  ul({ children }) {
    return <ul className="my-2 list-disc space-y-1 pl-5">{children}</ul>;
  },
  ol({ children }) {
    return <ol className="my-2 list-decimal space-y-1 pl-5">{children}</ol>;
  },
  p({ children }) {
    return <p className="my-2 first:mt-0 last:mb-0">{children}</p>;
  },
  h1({ children }) {
    return <p className="mt-3 mb-1 font-semibold">{children}</p>;
  },
  h2({ children }) {
    return <p className="mt-3 mb-1 font-semibold">{children}</p>;
  },
  h3({ children }) {
    return <p className="mt-3 mb-1 font-semibold">{children}</p>;
  },
  code({ children }) {
    return (
      <code className="rounded-[2px] bg-surface-2 px-1 font-mono text-[0.85em]">
        {children}
      </code>
    );
  },
  pre({ children }) {
    return (
      <pre className="my-2 overflow-x-auto rounded-[2px] bg-surface-2 p-3 text-xs">
        {children}
      </pre>
    );
  },
  img() {
    return null; // never load remote images named by the model
  },
};

const BARE_LINK =
  /\[(\/(?:players|clubs|teams|matches|competitions|assignments|reports|recruitment|shortlists|scouts)\/[0-9a-f-]{36})\](?!\()/g;

/** A small model sometimes writes "[/players/<id>]" without link text: make it a link. */
export function fixBareLinks(text: string): string {
  return text.replace(BARE_LINK, "[open]($1)");
}

export function Markdown({ text }: { text: string }) {
  text = fixBareLinks(text);
  return (
    <div className="text-[0.95rem] leading-relaxed break-words">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
