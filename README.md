# WPI-AI · AI Website Performance Investigator

An experiment in AI-assisted performance debugging. Give it a URL; it investigates and tells you which page section is behind a performance problem, what browser work hit it, and what to check first.

Every claim is labelled **observed**, **suspected** or **unknown** and backed by evidence. "Not enough evidence" is a valid answer.

> Status: early. The CLI runs; the investigation is not built yet.

## Run it
```bash
uv sync
cp .env.example .env
uv run wpi evidence https://example.com
```

## Stack
Python, uv, Typer, LangGraph, LangChain, Chrome DevTools MCP, PageSpeed Insights API.
