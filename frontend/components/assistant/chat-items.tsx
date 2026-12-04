"use client";

import { useState } from "react";

import { Markdown } from "@/components/assistant/markdown";
import {
  describeArgs,
  stepSummary,
  toolLabel,
  type ChatItem,
  type ToolStep,
} from "@/lib/agent";

export function UserBubble({ text }: { text: string }) {
  return (
    <div className="flex justify-end">
      <p className="max-w-[85%] rounded-[3px] bg-accent px-3.5 py-2 text-[0.95rem] whitespace-pre-wrap text-accent-ink shadow-[2px_2px_0_0_var(--volt)]">
        {text}
      </p>
    </div>
  );
}

export function Answer({ text }: { text: string }) {
  return (
    <div className="flex gap-3">
      <AssistantMark />
      <div className="min-w-0 flex-1 pt-0.5">
        <Markdown text={text} />
      </div>
    </div>
  );
}

export function AssistantMark({ busy = false }: { busy?: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={`mt-0.5 grid h-7 w-7 shrink-0 place-items-center rounded-[3px] bg-dugout text-volt ${busy ? "assistant-busy" : ""}`}
    >
      <svg viewBox="0 0 24 24" className="h-4 w-4" fill="currentColor">
        <circle cx="12" cy="12" r="3.2" />
        <circle
          cx="12"
          cy="12"
          r="8"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
        />
      </svg>
    </span>
  );
}

function StepIcon({ state }: { state: ToolStep["state"] }) {
  if (state === "running")
    return <span aria-hidden="true" className="step-spinner" />;
  return (
    <span
      aria-hidden="true"
      className={`grid h-4 w-4 place-items-center rounded-full text-[10px] font-bold ${
        state === "ok" ? "bg-ok-soft text-ok" : "bg-warn-soft text-warn"
      }`}
    >
      {state === "ok" ? "✓" : "!"}
    </span>
  );
}

/** The tool calls behind an answer: one line each, expandable to show what was asked. */
export function Steps({ steps }: { steps: ToolStep[] }) {
  const [open, setOpen] = useState(false);
  const running = steps.some((s) => s.state === "running");
  return (
    <div className="ml-10">
      <ul
        className="space-y-1 border-l-2 border-line pl-3 text-xs"
        aria-live="polite"
      >
        {steps.map((s) => {
          const summary = stepSummary(s);
          return (
            <li
              key={s.id}
              className="flex flex-wrap items-center gap-x-2 gap-y-0.5"
            >
              <StepIcon state={s.state} />
              <span className="font-medium">{toolLabel(s.name, s.state)}</span>
              {summary && <span className="opacity-60">· {summary}</span>}
              {open && (
                <span className="w-full pl-6 font-mono text-[11px] opacity-60">
                  {describeArgs(s.args)}
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {!running && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="mt-1 ml-3 text-[11px] uppercase tracking-wide opacity-50 hover:opacity-90"
        >
          {open ? "Hide details" : "Show details"}
        </button>
      )}
    </div>
  );
}

export function ChatItemView({ item }: { item: ChatItem }) {
  if (item.kind === "user") return <UserBubble text={item.text} />;
  if (item.kind === "answer") return <Answer text={item.text} />;
  return <Steps steps={item.steps} />;
}
