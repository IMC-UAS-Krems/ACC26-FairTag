# ADR-020: Frontend with Streamlit

- **Status:** Accepted
- **Date:** 25.11.2026

## Context

Brand users need a simple way to start an audit and see the result. For the demo we also want to show what the carbon-aware behaviour does: the current level, the zone and whether a report is waiting for greener electricity. Our team mostly knows Python and has little time left, so the frontend should be quick to build and easy to change.

## Options

1. **No frontend, only the API** (Swagger page `/docs` and Grafana). No extra work, but hard to use for a brand user and not convincing in the demo.
2. **Streamlit.** Web pages written in Python, with ready-made tables, charts and buttons.
3. **React (or another JavaScript framework).** Most flexible and closest to a real product, but a new language for us and much more work.
4. **HTML pages served by FastAPI.** No extra service, but every view and chart has to be built by hand.

## Decision

We use option 2: a small Streamlit app as its own service.

It shows:
- login with an API key, so a brand only sees its own data
- selecting a catalogue and starting an audit
- the score, and the full report if it is ready
- "report scheduled for greener energy" if the report is in the queue
- a carbon banner with the current level, intensity and zone (from `GET /carbon/status`)
- past audits, loaded from the cache

The frontend only talks to the FairTag API and the Carbon Controller. It has no logic of its own.

## Trade-offs

**Advantages**
- Python only, so everyone in the team can read and change it.
- Charts from the report generator (ADR-021) can be shown directly.
- Fast to build, which matters with our deadline.

**Disadvantages**
- Less control over the layout than with React.
- Streamlit reruns the whole page on every click, which is fine for a few users but not for many.
- One more container to run.

**Sustainability**

The frontend is small and does not use an LLM, so its energy use is very low. It makes the carbon-aware behaviour visible to the user (for example why a report is not ready yet), which helps to accept waiting for greener electricity.

## Consequences

- The frontend gets its own Dockerfile and Helm template, like the other services.
- The user logs in with the brand's API key; the frontend keeps it in the browser session only (the frontend pod has no key).
- The score and pair JSON format must be agreed with the data and AI part early.
