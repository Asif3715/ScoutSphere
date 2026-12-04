"""The AI agent subsystem (PRD section 4).

- `llm`: the provider seam. The rest of the agent only sees a LangChain chat model.
- `registry`: typed tools, each with an argument schema, the permissions it needs and a risk
  level, plus the executor that validates, authorizes, runs and audits every tool call.
- `tools`: the tools themselves. They call the same services as the REST API with the user's
  own `AuthContext`, so the agent can never do more than the user could by clicking.
- `testing`: a scripted chat model for deterministic tests (no network).
"""
