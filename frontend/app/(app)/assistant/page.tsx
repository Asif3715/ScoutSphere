"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import {
  Suspense,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";

import {
  Answer,
  AssistantMark,
  ChatItemView,
  Steps,
  UserBubble,
} from "@/components/assistant/chat-items";
import { SearchIcon } from "@/components/ui/icons";
import { Button, Card, ErrorText } from "@/components/ui/ui";
import {
  suggestions,
  toItems,
  toolLabel,
  type AgentStatus,
  type Conversation,
  type ConversationDetail,
  type ToolStep,
} from "@/lib/agent";
import { useAuth } from "@/lib/auth";
import { timeAgo } from "@/lib/format";
import { ApiError, apiFetch, apiStream, type StreamEvent } from "@/lib/http";
import type { Page } from "@/lib/types";

/** The reply being written right now, built from the event stream. */
type Live = {
  conversationId: string;
  question: string;
  baseCount: number; // stored messages before this turn
  text: string;
  steps: ToolStep[];
};

function phase(live: Live): string {
  const running = live.steps.find((s) => s.state === "running");
  if (running) return toolLabel(running.name, "running");
  if (live.text) return "Writing…";
  return live.steps.length ? "Putting it together…" : "Thinking…";
}

function ConversationList({
  activeId,
  onPick,
  onNew,
}: {
  activeId: string | null;
  onPick: (id: string) => void;
  onNew: () => void;
}) {
  const { activeOrgId } = useAuth();
  const qc = useQueryClient();
  const router = useRouter();
  const [q, setQ] = useState("");
  const list = useQuery({
    queryKey: ["agent-conversations", activeOrgId, q],
    queryFn: () =>
      apiFetch<Page<Conversation>>(
        `/agent/conversations?page_size=50${q ? `&q=${encodeURIComponent(q)}` : ""}`,
      ),
    enabled: !!activeOrgId,
  });
  const remove = useMutation({
    mutationFn: (id: string) =>
      apiFetch<void>(`/agent/conversations/${id}`, { method: "DELETE" }),
    onSuccess: (_, id) => {
      qc.invalidateQueries({ queryKey: ["agent-conversations"] });
      if (id === activeId) router.replace("/assistant");
    },
  });

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <Button onClick={onNew} className="w-full">
        + New conversation
      </Button>
      <label className="relative block">
        <span className="sr-only">Search conversations</span>
        <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 opacity-50" />
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search"
          className="field-input w-full pl-8 text-sm"
        />
      </label>
      <ul className="-mx-1 min-h-0 flex-1 space-y-0.5 overflow-y-auto px-1">
        {list.data?.items.map((c) => (
          <li key={c.id} className="group relative">
            <button
              type="button"
              onClick={() => onPick(c.id)}
              aria-current={c.id === activeId ? "page" : undefined}
              className={`w-full rounded-[2px] px-2.5 py-2 pr-8 text-left text-sm hover:bg-hover ${
                c.id === activeId ? "bg-surface-2 font-medium" : ""
              }`}
            >
              <span className="line-clamp-2">
                {c.title ?? "New conversation"}
              </span>
              <span className="mt-0.5 block text-[11px] opacity-50">
                {timeAgo(c.last_message_at)}
              </span>
            </button>
            <button
              type="button"
              aria-label={`Delete “${c.title ?? "conversation"}”`}
              onClick={() => {
                if (
                  window.confirm(
                    "Delete this conversation? This cannot be undone.",
                  )
                )
                  remove.mutate(c.id);
              }}
              className="absolute top-2 right-1.5 rounded-[2px] px-1.5 text-sm opacity-0 group-hover:opacity-60 hover:!opacity-100 hover:text-bad focus:opacity-100"
            >
              ×
            </button>
          </li>
        ))}
        {list.data && list.data.items.length === 0 && (
          <li className="px-2.5 py-2 text-sm opacity-60">
            {q ? "No matching conversations." : "No conversations yet."}
          </li>
        )}
      </ul>
    </div>
  );
}

function Composer({
  busy,
  onSend,
  onStop,
}: {
  busy: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  }, [text]);

  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    const value = text.trim();
    if (!value || busy) return;
    onSend(value);
    setText("");
  };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing)
      submit(e);
  };

  return (
    <form
      onSubmit={submit}
      className="flex items-end gap-2 rounded-[3px] border border-line-strong bg-surface p-2 focus-within:border-ink"
    >
      <label htmlFor="assistant-input" className="sr-only">
        Message the assistant
      </label>
      <textarea
        id="assistant-input"
        ref={ref}
        rows={1}
        value={text}
        maxLength={4000}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={onKey}
        placeholder="Ask about players, squads, scouting or recruitment…"
        className="max-h-[180px] min-h-[2.25rem] flex-1 resize-none border-0 bg-transparent px-2 py-1.5 text-[0.95rem] focus:ring-0 focus:outline-none"
      />
      {busy ? (
        <Button type="button" variant="secondary" onClick={onStop}>
          Stop
        </Button>
      ) : (
        <Button type="submit" disabled={!text.trim()}>
          Send
        </Button>
      )}
    </form>
  );
}

function Assistant() {
  const { activeOrgId, can } = useAuth();
  const router = useRouter();
  const params = useSearchParams();
  const qc = useQueryClient();
  const conversationId = params.get("c");
  const [live, setLive] = useState<Live | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showList, setShowList] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);

  const status = useQuery({
    queryKey: ["agent-status", activeOrgId],
    queryFn: () => apiFetch<AgentStatus>("/agent/status"),
    enabled: !!activeOrgId,
  });
  const detail = useQuery({
    queryKey: ["agent-conversation", activeOrgId, conversationId],
    queryFn: () =>
      apiFetch<ConversationDetail>(`/agent/conversations/${conversationId}`),
    enabled: !!activeOrgId && !!conversationId,
  });

  const stored = detail.data?.messages ?? [];
  const liveHere = live && live.conversationId === conversationId ? live : null;
  const items = toItems(
    liveHere ? stored.slice(0, liveHere.baseCount) : stored,
  );

  // Follow the conversation as it grows, unless the user has scrolled up to read.
  const nearBottom = useRef(true);
  useEffect(() => {
    const el = scroller.current;
    if (el && nearBottom.current) el.scrollTop = el.scrollHeight;
  }, [items.length, liveHere?.text, liveHere?.steps.length, error]);

  const open = (id: string | null) => {
    setError(null);
    setShowList(false);
    router.replace(id ? `/assistant?c=${id}` : "/assistant");
  };

  const send = async (text: string) => {
    setError(null);
    let id = conversationId;
    try {
      if (!id) {
        const conv = await apiFetch<Conversation>("/agent/conversations", {
          method: "POST",
          json: {},
        });
        id = conv.id;
        router.replace(`/assistant?c=${id}`);
      }
    } catch (e) {
      setError(
        e instanceof ApiError ? e.message : "Could not start a conversation",
      );
      return;
    }
    const target = id;
    nearBottom.current = true;
    setLive({
      conversationId: target,
      question: text,
      baseCount: conversationId ? stored.length : 0,
      text: "",
      steps: [],
    });
    const controller = new AbortController();
    abort.current = controller;

    const onEvent = (ev: StreamEvent) => {
      if (ev.type === "token") {
        setLive((l) => l && { ...l, text: l.text + String(ev.text ?? "") });
      } else if (ev.type === "tool_start") {
        setLive(
          (l) =>
            l && {
              ...l,
              text: "", // text before a tool call was the model thinking aloud
              steps: [
                ...l.steps,
                {
                  id: String(ev.call_id),
                  name: String(ev.name),
                  args: (ev.args as Record<string, unknown>) ?? {},
                  state: "running",
                },
              ],
            },
        );
      } else if (ev.type === "tool_end") {
        setLive(
          (l) =>
            l && {
              ...l,
              steps: l.steps.map((s) =>
                s.id === ev.call_id
                  ? {
                      ...s,
                      state: ev.ok ? "ok" : "failed",
                      data: ev.data,
                      errorCode: (ev.error_code as string) ?? null,
                    }
                  : s,
              ),
            },
        );
      } else if (ev.type === "error") {
        setError(String(ev.message ?? "Something went wrong"));
      }
    };

    try {
      await apiStream(
        `/agent/conversations/${target}/messages`,
        { content: text },
        onEvent,
        controller.signal,
      );
    } catch (e) {
      if (controller.signal.aborted)
        setError("Stopped. The partial answer was not saved.");
      else
        setError(e instanceof ApiError ? e.message : "The connection was lost");
    } finally {
      abort.current = null;
      await Promise.all([
        qc.invalidateQueries({
          queryKey: ["agent-conversation", activeOrgId, target],
        }),
        qc.invalidateQueries({ queryKey: ["agent-conversations"] }),
      ]);
      setLive(null);
    }
  };

  if (!can("agent:use"))
    return <p className="text-sm">You do not have access to the assistant.</p>;

  const disabled = status.data && !status.data.enabled;
  const empty = !conversationId && !liveHere;

  return (
    <div className="-my-2 flex h-[calc(100dvh-7.5rem)] min-h-[28rem] gap-6 md:h-[calc(100dvh-10rem)]">
      {/* conversation history: a column on large screens, a drawer on small ones */}
      <aside
        className={`${showList ? "fixed inset-0 z-30 block bg-paper p-4" : "hidden"} w-full shrink-0 xl:static xl:block xl:w-64 xl:p-0`}
      >
        {showList && (
          <div className="mb-3 flex justify-end xl:hidden">
            <Button variant="secondary" onClick={() => setShowList(false)}>
              Close
            </Button>
          </div>
        )}
        <ConversationList
          activeId={conversationId}
          onPick={(id) => open(id)}
          onNew={() => open(null)}
        />
      </aside>

      <section className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between gap-3 border-b border-line pb-3">
          <div className="min-w-0">
            <p className="eyebrow text-link">Assistant</p>
            <h1 className="truncate ![text-wrap:nowrap] !text-2xl !leading-tight">
              {conversationId
                ? (detail.data?.title ?? "Conversation")
                : "New conversation"}
            </h1>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {status.data?.model && (
              <span className="hidden font-mono text-[11px] opacity-50 sm:inline">
                {status.data.model}
              </span>
            )}
            <Button
              variant="secondary"
              className="xl:hidden"
              onClick={() => setShowList(true)}
            >
              History
            </Button>
          </div>
        </header>

        <div
          ref={scroller}
          onScroll={(e) => {
            const el = e.currentTarget;
            nearBottom.current =
              el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
          className="min-h-0 flex-1 overflow-y-auto py-5"
          aria-live="polite"
          aria-busy={!!liveHere}
        >
          <div className="mx-auto max-w-3xl space-y-4 px-1">
            {disabled && (
              <Card className="text-sm">
                The assistant is not set up on this server yet. An administrator
                needs to add an OpenRouter API key.
              </Card>
            )}
            {empty && !disabled && (
              <div className="space-y-4 pt-6 text-center">
                <div className="flex justify-center">
                  <AssistantMark />
                </div>
                <div className="space-y-1">
                  <h2 className="text-xl font-semibold">Ask about your club</h2>
                  <p className="text-sm opacity-70">
                    It reads live data you are allowed to see: players, squads,
                    scouting and recruitment. It cannot change anything yet.
                  </p>
                </div>
                <div className="flex flex-wrap justify-center gap-2">
                  {suggestions(can).map((s) => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => send(s)}
                      className="chip-outline rounded-[2px] px-3 py-1.5 text-sm hover:bg-hover"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {detail.isLoading && conversationId && !liveHere && (
              <p className="text-sm opacity-60" aria-busy="true">
                Loading conversation…
              </p>
            )}
            {detail.error && !liveHere && (
              <ErrorText>{detail.error.message}</ErrorText>
            )}

            {items.map((item) => (
              <ChatItemView key={item.id} item={item} />
            ))}

            {liveHere && (
              <>
                <UserBubble text={liveHere.question} />
                {liveHere.steps.length > 0 && <Steps steps={liveHere.steps} />}
                {liveHere.text ? (
                  <Answer text={liveHere.text} />
                ) : (
                  <div className="flex items-center gap-3">
                    <AssistantMark busy />
                    <span className="text-sm opacity-70">
                      {phase(liveHere)}
                    </span>
                  </div>
                )}
              </>
            )}
            {error && (
              <p
                role="alert"
                className="ml-10 rounded-[2px] bg-bad-soft px-3 py-2 text-sm text-bad"
              >
                {error}
              </p>
            )}
          </div>
        </div>

        <div className="mx-auto w-full max-w-3xl">
          <Composer
            busy={!!live}
            onSend={send}
            onStop={() => abort.current?.abort()}
          />
          <p className="mt-1.5 text-center text-[11px] opacity-50">
            Answers can be wrong. Check important facts on the linked pages.
          </p>
        </div>
      </section>
    </div>
  );
}

export default function AssistantPage() {
  return (
    <Suspense fallback={<p aria-busy="true">Loading…</p>}>
      <Assistant />
    </Suspense>
  );
}
