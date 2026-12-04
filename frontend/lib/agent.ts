/** Types and display helpers for the AI assistant. */

export type AgentStatus = {
  enabled: boolean;
  model: string | null;
  max_steps: number;
};

export type Conversation = {
  id: string;
  title: string | null;
  model: string;
  created_at: string;
  last_message_at: string;
};

export type ToolCall = {
  id: string;
  name: string;
  args: Record<string, unknown>;
};

export type AgentMessage = {
  id: string;
  role: "user" | "assistant" | "tool";
  content: string;
  tool_calls: ToolCall[] | null;
  tool_call_id: string | null;
  tool_name: string | null;
  data: unknown;
  ok: boolean | null;
  created_at: string;
};

export type ConversationDetail = Conversation & { messages: AgentMessage[] };

/** One tool call as the UI shows it: running, done or failed. */
export type ToolStep = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  state: "running" | "ok" | "failed";
  data?: unknown;
  errorCode?: string | null;
};

/** What the conversation view renders, in order. */
export type ChatItem =
  | { kind: "user"; id: string; text: string }
  | { kind: "answer"; id: string; text: string }
  | { kind: "steps"; id: string; steps: ToolStep[] };

/**
 * Turns stored messages into display items: questions, answers, and the tool calls between
 * them (each paired with its result), with consecutive tool calls grouped together.
 */
export function toItems(messages: AgentMessage[]): ChatItem[] {
  const results = new Map<string, AgentMessage>();
  for (const m of messages)
    if (m.role === "tool" && m.tool_call_id) results.set(m.tool_call_id, m);

  const items: ChatItem[] = [];
  for (const m of messages) {
    if (m.role === "user") {
      items.push({ kind: "user", id: m.id, text: m.content });
    } else if (m.role === "assistant") {
      if (m.content.trim())
        items.push({ kind: "answer", id: m.id, text: m.content });
      const calls = m.tool_calls ?? [];
      if (calls.length) {
        const steps: ToolStep[] = calls.map((c) => {
          const r = results.get(c.id);
          return {
            id: c.id,
            name: c.name,
            args: c.args,
            state: !r ? "failed" : r.ok ? "ok" : "failed",
            data: r?.data,
            errorCode: r && !r.ok ? errorCode(r.data) : r ? null : "not_run",
          };
        });
        const last = items.at(-1);
        if (last?.kind === "steps") last.steps.push(...steps);
        else items.push({ kind: "steps", id: `steps-${m.id}`, steps });
      }
    }
  }
  return items;
}

function errorCode(data: unknown): string | null {
  if (data && typeof data === "object" && "error" in data) {
    const e = (data as { error?: { code?: string } }).error;
    return e?.code ?? null;
  }
  return null;
}

const LABELS: Record<string, [running: string, done: string]> = {
  search_players: ["Searching players", "Searched players"],
  get_player: ["Opening player profile", "Read player profile"],
  get_player_career: ["Reading career history", "Read career history"],
  compare_players: ["Comparing players", "Compared players"],
  search_clubs: ["Searching clubs", "Searched clubs"],
  get_club: ["Opening club", "Read club"],
  list_teams: ["Listing teams", "Listed teams"],
  get_team_squad: ["Reading squad", "Read squad"],
  search_competitions: ["Searching competitions", "Searched competitions"],
  get_competition: ["Opening competition", "Read competition"],
  search_matches: ["Searching matches", "Searched matches"],
  get_match: ["Opening match", "Read match"],
  search_scouts: ["Searching scouts", "Searched scouts"],
  list_assignments: ["Checking assignments", "Checked assignments"],
  assignment_overview: ["Counting assignments", "Counted assignments"],
  get_assignment: ["Opening assignment", "Read assignment"],
  search_reports: ["Searching scouting reports", "Searched scouting reports"],
  get_report: ["Reading scouting report", "Read scouting report"],
  list_requirements: ["Checking requirements", "Checked requirements"],
  get_requirement: ["Opening requirement", "Read requirement"],
  list_candidates: ["Reading the pipeline", "Read the pipeline"],
  find_candidates_for_requirement: ["Finding candidates", "Found candidates"],
  list_shortlists: ["Checking shortlists", "Checked shortlists"],
  get_shortlist: ["Opening shortlist", "Read shortlist"],
  list_members: ["Listing members", "Listed members"],
  list_my_notifications: ["Checking notifications", "Checked notifications"],
  analyze_squad: ["Analysing squad", "Analysed squad"],
  pipeline_summary: ["Analysing pipeline", "Analysed pipeline"],
  scout_activity: ["Analysing scout activity", "Analysed scout activity"],
};

export function toolLabel(name: string, state: ToolStep["state"]): string {
  const pair = LABELS[name];
  if (!pair) return name.replaceAll("_", " ");
  return state === "running" ? `${pair[0]}…` : pair[1];
}

const ERRORS: Record<string, string> = {
  invalid_arguments: "asked the wrong way, retried",
  unknown_tool: "not available to you",
  not_found: "not found",
  forbidden: "not allowed",
  not_run: "not run",
  repeated_call: "already asked, skipped",
  internal_error: "failed",
};

/** A few words on what a step returned: "4 results", "not found"... */
export function stepSummary(step: ToolStep): string | null {
  if (step.state === "running") return null;
  if (step.state === "failed") return ERRORS[step.errorCode ?? ""] ?? "failed";
  const d = step.data;
  if (!d || typeof d !== "object") return null;
  const o = d as Record<string, unknown>;
  if (typeof o.total === "number")
    return `${o.total} result${o.total === 1 ? "" : "s"}`;
  for (const v of Object.values(o))
    if (Array.isArray(v)) return `${v.length} item${v.length === 1 ? "" : "s"}`;
  return null;
}

/** Arguments as short "key: value" text, for the expanded step. */
export function describeArgs(args: Record<string, unknown>): string {
  const parts = Object.entries(args)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => {
      const value = Array.isArray(v) ? `${v.length} items` : String(v);
      const short = /^[0-9a-f-]{36}$/.test(value) ? "(a record)" : value;
      return `${k.replaceAll("_", " ")}: ${short}`;
    });
  return parts.join(" · ") || "no filters";
}

/** Starter questions, chosen by what the user can see. */
export function suggestions(can: (p: string) => boolean): string[] {
  const out: string[] = [];
  if (can("players:read")) out.push("Find left backs under 21");
  if (can("recruitment:read"))
    out.push("Which recruitment candidates look stuck?");
  if (can("clubs:read")) out.push("Where is our first team squad thin?");
  if (can("assignments:read")) out.push("What assignments are due this week?");
  if (can("scouts:read") && can("reports:read"))
    out.push("How productive have our scouts been lately?");
  if (can("reports:read"))
    out.push("Summarise the latest approved scouting reports");
  return out.slice(0, 4);
}
