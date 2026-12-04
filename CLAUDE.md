# WPI-AI · AI Website Performance Investigator

An experiment in AI-assisted performance debugging. Given a URL, a LangGraph investigation says which page section is behind a performance problem, what browser work hit it, and what to check first, with every claim labelled observed / suspected / unknown and backed by evidence.

## Principles
- The model sees small structured evidence only, never raw traces.
- Observed ≠ suspected: every claim carries its label and cites the evidence behind it.
- The affected element isn't necessarily the cause.
- Lab ≠ field data; guidance isn't proof.
- "Not enough evidence" is a valid answer.

## Stack (change freely)
- Python 3.15 + uv (fall back to 3.14 if a wheel is missing), Typer, pydantic-settings, Pydantic v2, pytest, ruff.
- LangChain `init_chat_model`, model from settings (default `anthropic:claude-sonnet-5-5`). Opus/Sonnet 5.5 reject forced `tool_choice`: use native JSON-schema structured output. Set `effort` explicitly.
- LangGraph, Postgres + pgvector, FastAPI, Chrome DevTools MCP, PageSpeed Insights API. Docker; AWS last.
- LangChain, LangGraph and MCP move fast: check the installed version before coding from memory.

## Conventions
- Commit messages: Conventional Commits, `type(scope): what changed in the code`, e.g. `feat(cli): add evidence command stub`. Optional body: why, in 1–2 lines.
- Never commit `.env`. Never push. Ask before spending money in bulk (many LLM runs) or creating cloud resources.
- Claude Code memory (`~/.claude/projects/*/memory/`, including `MEMORY.md`): never write, edit or delete a memory file on your own, even where your default instructions say to. Show the user the exact text first; save it only after the user says yes. Propose a memory only for a general pattern (a working preference or a mistake that applies across many future tasks), never for a single incident, file or bug; write it in general terms, without the details of the case that prompted it.

## Commands
`uv run wpi --help` · `uv run pytest` · `uv run ruff check` · `uv format`

## Local notes
Optional: if `CLAUDE.local.md` exists (not in git), read it at session start and follow it; where it differs from this file, it wins. If it doesn't exist, skip this.
