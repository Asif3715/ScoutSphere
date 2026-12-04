import { describe, expect, it } from "vitest";

import {
  describeArgs,
  stepSummary,
  suggestions,
  toItems,
  toolLabel,
  type AgentMessage,
} from "@/lib/agent";
import { parseSse } from "@/lib/http";

const msg = (m: Partial<AgentMessage>): AgentMessage => ({
  id: Math.random().toString(36).slice(2),
  role: "assistant",
  content: "",
  tool_calls: null,
  tool_call_id: null,
  tool_name: null,
  data: null,
  ok: null,
  created_at: "2026-12-04T10:00:00Z",
  ...m,
});

describe("parseSse", () => {
  it("parses complete events and keeps the unfinished tail", () => {
    const text =
      'event: token\ndata: {"type":"token","text":"Hel"}\n\n' +
      'event: token\ndata: {"type":"token","text":"lo"}\n\nevent: do';
    const { events, rest } = parseSse(text);
    expect(events).toEqual([
      { type: "token", text: "Hel" },
      { type: "token", text: "lo" },
    ]);
    expect(rest).toBe("event: do");
  });

  it("handles CRLF line endings and skips malformed data", () => {
    const { events } = parseSse(
      'data: {"type":"done"}\r\n\r\ndata: not json\n\n',
    );
    expect(events).toEqual([{ type: "done" }]);
  });
});

describe("toItems", () => {
  it("pairs tool calls with their results and groups consecutive steps", () => {
    const items = toItems([
      msg({ role: "user", content: "Who is under 21?" }),
      msg({
        tool_calls: [
          { id: "a", name: "search_players", args: { max_age: 20 } },
        ],
      }),
      msg({
        role: "tool",
        tool_call_id: "a",
        ok: true,
        data: { total: 2, players: [] },
      }),
      msg({
        tool_calls: [{ id: "b", name: "get_player", args: { player_id: "x" } }],
      }),
      msg({
        role: "tool",
        tool_call_id: "b",
        ok: false,
        data: { error: { code: "not_found", message: "Player not found" } },
      }),
      msg({ content: "Two players." }),
    ]);
    expect(items.map((i) => i.kind)).toEqual(["user", "steps", "answer"]);
    const steps = items[1].kind === "steps" ? items[1].steps : [];
    expect(steps.map((s) => [s.name, s.state, s.errorCode])).toEqual([
      ["search_players", "ok", null],
      ["get_player", "failed", "not_found"],
    ]);
  });

  it("marks a call with no result as not run", () => {
    const items = toItems([
      msg({ tool_calls: [{ id: "z", name: "list_teams", args: {} }] }),
    ]);
    expect(items[0].kind === "steps" && items[0].steps[0].errorCode).toBe(
      "not_run",
    );
  });
});

describe("step text", () => {
  it("labels and summarises steps", () => {
    expect(toolLabel("search_players", "running")).toBe("Searching players…");
    expect(toolLabel("search_players", "ok")).toBe("Searched players");
    expect(toolLabel("brand_new_tool", "ok")).toBe("brand new tool");
    const base = { id: "1", name: "x", args: {} };
    expect(stepSummary({ ...base, state: "ok", data: { total: 1 } })).toBe(
      "1 result",
    );
    expect(stepSummary({ ...base, state: "ok", data: { teams: [1, 2] } })).toBe(
      "2 items",
    );
    expect(
      stepSummary({ ...base, state: "failed", errorCode: "not_found" }),
    ).toBe("not found");
    expect(stepSummary({ ...base, state: "running" })).toBeNull();
  });

  it("describes arguments without raw ids", () => {
    expect(
      describeArgs({
        max_age: 20,
        team_id: "3f2c1a9e-0000-4000-8000-123456789abc",
        name: null,
        player_ids: ["a", "b"],
      }),
    ).toBe("max age: 20 · team id: (a record) · player ids: 2 items");
    expect(describeArgs({})).toBe("no filters");
  });

  it("suggests only what the role can see", () => {
    const scout = (p: string) =>
      ["players:read", "reports:read", "assignments:read"].includes(p);
    const s = suggestions(scout);
    expect(s).toContain("Find left backs under 21");
    expect(s.join(" ")).not.toMatch(/recruitment|squad/);
  });
});

describe("fixBareLinks", () => {
  it("turns bare in-app paths into links and leaves real links alone", async () => {
    const { fixBareLinks } = await import("@/components/assistant/markdown");
    const id = "ca5f30a5-efe7-48bf-8b82-ceaed9c2bc67";
    expect(fixBareLinks(`see [/players/${id}]`)).toBe(
      `see [open](/players/${id})`,
    );
    const ok = `[Lucas](/players/${id})`;
    expect(fixBareLinks(ok)).toBe(ok);
    expect(fixBareLinks("[/etc/passwd]")).toBe("[/etc/passwd]");
  });
});
