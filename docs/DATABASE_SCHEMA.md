# Database schema design

Conventions: UUID PKs, `timestamptz` (UTC), `created_at`/`updated_at`, explicit FKs and indexes, money as integer minor units + ISO currency, JSONB only for genuinely flexible attributes. Tables are introduced by the migration of the phase that needs them. Extensions enabled in baseline: `pgcrypto`, `pg_trgm`, `citext`.

## Tenancy rule
Tables marked **[org]** carry `organization_id` (NOT NULL, indexed, FK). **[global]** tables are not tenant-owned. **[mixed]** tables are global entities with a visibility field plus org-owned overlay tables.

## Entities by phase

| Phase | Tables |
|---|---|
| 1 Identity | users (citext email), user_sessions (hashed refresh tokens), roles, permissions, role_permissions, organization_members [org], invitations [org], audit_logs |
| 2 Orgs/clubs | organizations, clubs [mixed: `organization_id` NULL = reference club], club_settings [org] |
| 3 Players | players [mixed: visibility enum], player_positions, player_career_history, player_statistics, player_media, player_documents, player_availability (restricted), teams [org], team_players [org], player_claims |
| 4 Scouts/matches | scout_profiles [org], scout_specializations, competitions, competition_seasons, competition_participants, matches, match_events, match_statistics |
| 5 Assignments/reports | scout_assignments [org], assignment_history [org], scouting_reports [org], scouting_report_ratings, scouting_report_versions, scouting_report_reviews, notifications |
| 6 Recruitment | recruitment_requirements [org], recruitment_candidates [org], shortlists [org], shortlist_players, recruitment_stage_history [org] |
| 7-8 Agent | conversations, conversation_messages, agent_executions, agent_approvals (args hash, expiry), idempotency_keys |
| 9 Trials | trials [org], trial_participants, trial_evaluations |
| 10 Contracts | contracts [org], transfers [org], transfer_proposals, negotiations, agents, player_representatives |
| 11 RAG | uploaded_files [org], document_chunks_metadata [org] (vectors in Qdrant) |

## Key relationships
- `clubs.organization_id` nullable: managed vs reference club.
- `player_career_history` links global `players` to `clubs` (any kind) with date ranges (CHECK start <= end; no overlapping full-time spells enforced in service).
- `team_players` links `players` to org-owned `teams`; moving club never duplicates a player.
- `scouting_reports` (subjective, org-private) are separate from `player_statistics` / `match_statistics` (objective).
- Status machines (assignments, reports, recruitment stages) use enum/check constraints plus append-only history tables.

Detailed column definitions are written with each phase's models and kept here in sync.

## Implemented so far

**Phase 1 (migration 0002):** users, user_sessions, roles, permissions, role_permissions, organizations, organization_members, audit_logs.

**Phase 2 (migration 0003):**
- `organizations` gains `description`, `created_by_user_id`.
- `clubs`: nullable `organization_id` (NULL = reference club), contact/profile fields, `archived_at`. Unique `(organization_id, lower(name))` for active managed clubs; trigram index on `name`; `founded_year` CHECK 1800-2100.
- `invitations`: `email` (citext), `role_id`, `token_hash` (sha256, unique), `status` pending/accepted/revoked, `expires_at`. Partial unique index allows one pending invitation per `(organization_id, email)`.

**Phase 3 (migration 0004, players and teams):**
- `players` (global identity): DOB, nationality, body measurements, primary position, `visibility` (private/network/public), `owner_organization_id` (creating org, nullable for self-registered players), `claimed_by_user_id` (reserved for profile claiming), `archived_at`. CHECK constraints on height, weight, foot, position, visibility. Trigram index on `lower(full_name)` for search and duplicate detection.
- `player_positions`: secondary positions. `player_career_history`: one row per club spell, `end_date >= start_date`, `team_player_id` marks spells opened by squad registration. `player_media`: org-private http(s) links.
- `teams`: belong to one managed club; unique active name per club. `team_players`: squad memberships; rows are never deleted (`status` active/left); partial unique indexes allow one active membership per player per team and one active holder per squad number.
- Deferred to later phases: contract and market-value fields (contracts phase), injury/availability records, player self-claim workflow, real file storage for media.

**Phase 4 (migration 0005, scouts and matches):**
- `scout_profiles` (one per organization member, `experience_years` CHECK 0-60, `is_active`) and `scout_specializations` (composite key of profile, kind `position|age_group|region`, value).
- `competitions` (`organization_id` NULL = global), unique active name per scope via a `coalesce(organization_id, zero-uuid), lower(name)` index. `competition_seasons` (unique name per competition, `end_date >= start_date`), `competition_participants` (unique club per season).
- `matches` (global when `organization_id` is NULL): CHECKs for different clubs, valid status, paired non-negative scores, and finished-implies-scored. `match_events` (type, minute 0-150, optional player), `match_statistics` (one row per club per match; possession 0-100, shots on target <= shots).
- Deferred: scout assignments and assigned competitions/matches (Phase 5), match-level player statistics (advanced statistics, later).

**Phase 5 (migration 0006, assignments, reports, notifications):**
- `scout_assignments`: exactly one target (match, competition or player) enforced by a CHECK; status CHECK; `deadline`, `reminder_sent_at`. `assignment_history` is append-only with a database-generated `seq` so ordering never depends on timestamps (rows written in one transaction share `created_at`).
- `scouting_reports` (subjective, org-private; optional assignment, match, club), `scouting_report_ratings` (20 attributes, 1-10 by CHECK), `scouting_report_versions` (immutable JSONB snapshot per submission), `scouting_report_reviews` (decision, comment, version reviewed).
- `notifications` (per user, `seq` ordering, `read_at`) and `notification_preferences` (per user and type).
- Deferred: configurable rating scales, WebSocket push, email delivery.

**Phase 6 (migration 0007, recruitment):**
- `recruitment_requirements` (org-private; criteria columns plus a JSONB map of minimum attribute ratings; `budget` stored but not used for matching until the contracts phase).
- `recruitment_candidates` (one row per requirement and player), `candidate_status_history` (append-only, DB-generated `seq` ordering).
- `shortlists`, `shortlist_players` (notes, priority), `shortlist_shares` (view-only grants to colleagues).
- Deferred: contracts/transfer fields, trials.

**Player photos (migration 0008):**
- `players.photo_key` (storage key of the processed photo; the thumbnail key is derived) and `players.photo_updated_at`. Files live outside the database, under `MEDIA_ROOT` (a Docker volume locally); the storage layer is an interface so object storage can replace it.

**Player accounts (migration 0009):**
- `players.open_to_offers` (bool, default false) and `players.contact_email`; `players.claimed_by_user_id` (existing, unique) is set only by an approved claim.
- `player_claims`: `player_id`, `user_id` (the claimant), `organization_id` (the owner at request time, who reviews), `status` (pending / approved / rejected / cancelled), `message`, `decided_by_user_id`, `decided_at`, `decision_note`. A partial unique index allows one pending claim per (player, user).
- Migration 0010 adds a partial unique index so an account can have only one pending claim at a time.

**AI agent foundations (migration 0011):**
- `agent_conversations` (per user and organization; `title`, `model`, `last_message_at`) and `agent_messages` (`seq` ordering; `role` user / assistant / tool; `tool_calls` JSONB on assistant turns, `tool_call_id` / `tool_name` on tool turns). Conversation memory only: records are always re-read from the services.
- `agent_approvals`: a proposed write waiting for the user. Stores the tool name, risk, validated `arguments`, `args_hash` (SHA-256 of the canonical tool name + arguments, so what runs is exactly what was shown), a plain-language `summary`, `status` (pending / approved / rejected / expired / executed / failed) and `expires_at`.
- `agent_executions`: one row per tool call (tool, risk, arguments, status succeeded / failed / denied / approval_required, error code, duration). Conversation, user and organization links are `SET NULL` so the audit trail outlives a deleted chat. A partial unique index on `idempotency_key` makes an approved write run at most once.
- LangGraph's checkpoint tables arrive with the agent loop (milestone 2) and are created by its own setup, not by Alembic.
