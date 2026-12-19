# WPI-AI · Website Performance Investigator

An AI agent that investigates why a web page is slow for real users.

Give it a URL. It checks whether real users see a Core Web Vitals problem, gathers lab and browser-trace evidence, runs controlled experiments in headless Chrome, and writes a report: which page section is behind the problem, what browser work hit it, and what to check first.

Every claim is labelled **observed**, **suspected** or **unknown** and cites the evidence behind it. "Not enough evidence" is a valid answer.

> Status: working prototype.

## How it works

The investigation is a LangGraph state graph:

```mermaid
flowchart LR
    URL([URL]) --> Gate{Do real users<br/>fail a Core Web Vital?}
    Gate -- no --> Stop([Stop: nothing to fix])
    Gate -- yes --> Lab[Lab report<br/>PageSpeed Insights]
    Gate -- yes --> Trace[Browser trace<br/>Chrome DevTools MCP]
    Lab --> Suspects[Compare sources,<br/>pick suspects]
    Trace --> Suspects
    Suspects --> Baseline[Baseline loads]
    Baseline --> Agent[Investigator agent]
    Agent <--> Tools[[Tools: run experiment ·<br/>get details · field data ·<br/>record finding]]
    Agent --> Report([Labelled report])
```

1. **Real-user gate.** Field data from the Chrome UX Report decides whether there is a problem worth investigating. If there isn't, the run stops there.
2. **Evidence.** A lab run and a recorded browser trace are collected in parallel. Each is turned into a small set of facts with ids that the agent can cite.
3. **Suspects and baseline.** The scripts and resources most likely to cause each failing metric become suspects. The page is then loaded several times to measure normal variation.
4. **Investigation.** An LLM agent decides which experiments to run. One experiment blocks a suspect, reloads the page and compares the result against the baseline. A vision check confirms the page still renders without it. The agent records findings that cite the evidence, within fixed limits on the number of tests and on time.
5. **Report.** The findings and the cited evidence are written up as a Markdown report.

## Run it

You need Python 3.15, [uv](https://docs.astral.sh/uv/), Node.js (for `npx`), Google Chrome, an Anthropic API key, and a Google API key with the PageSpeed Insights and Chrome UX Report APIs enabled.

```bash
uv sync
cp .env.example .env        # set ANTHROPIC_API_KEY and PSI_API_KEY
uv run wpi investigate https://example.com
```

| Option | What it does |
|---|---|
| `--device desktop` | Investigate the desktop experience (default: `mobile`). |
| `--force` | Investigate even when real users pass. |
| `--from-run runs/<run>` | Replay saved evidence instead of collecting it again. |

Each run saves its evidence, experiments, findings and report under `runs/<timestamp>_<host>/`.

To collect the evidence without running the agent:

```bash
uv run wpi evidence https://example.com
```

## Evals

`wpi eval` rebuilds reports from saved runs (no browser) and scores them with code checks: every failing metric answered, every cited id exists, the expected culprit cited, the expected label, and no `observed` cause once the test results are removed. Each case runs several times, so scores are pass counts.

```bash
uv run wpi eval --repeats 3 --note baseline
```

Cases and results stay local in `evals/cases/` and `evals/results/`; [evals/example-case.yaml](evals/example-case.yaml) shows the format.

## Stack

Python · LangGraph · LangChain · Claude · Chrome DevTools MCP · PageSpeed Insights API · Chrome UX Report API · Pydantic · Typer · uv

## What's next

- Memory of past investigations (Postgres + pgvector), so a new page starts from causes already seen on similar pages.
- An HTTP API (FastAPI) and a Docker image.
- Cloud deployment.
