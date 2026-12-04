# Sustainability trade-offs

Owner: Jessica Iozo · Status: 02.12.2026

FairTag saves CO₂ by changing *when*, *where* and *with which model* the AI work
runs. None of this is free. This page lists what each measure saves, what it
costs, and why we accept the cost. The measured numbers are in the
[SLO test report](slo-test-report.md) (T8); the estimate itself is explained in ADR-019.

## What saves CO₂, and what it costs

| Measure | Saves | Costs | Why we accept it |
|---|---|---|---|
| **Cache by catalogue version** (ADR-004) | A repeated audit of an unchanged catalogue runs no LLM at all. | Storage in PostgreSQL; a changed catalogue must be detected (hash at import). | The cheapest audit is the one that never runs. Storage costs almost no energy. |
| **"Running" instead of a second matching** (#24) | A second click while matching runs does not start the same matching again. | The user waits; the page has to ask again (every 30 s). | Without it, a timeout and a second click double the energy of the most expensive step. |
| **Small model outside GREEN** (ADR-002) | The large model needs about 3× the power of the small one (our estimate: 30 W vs 10 W). | The small model finds fewer correct pairs (target F1 ≥ 0.90 instead of ≥ 0.95). | The score itself is a fixed formula; a few missed pairs change it less than running the large model on a dirty grid. |
| **llm-large off in RED** (ADR-002, ADR-008) | No idle power of a loaded large model while the grid is dirty. | Switching on again takes time (model from the volume, about 10 s in our first test); one more component (Scaler) with its own small idle cost. | The model stays on its volume, so switching on does not download it again. |
| **Full report waits for GREEN** (ADR-001, report CronJob) | The heaviest optional work (charts + LLM comments) runs on clean electricity. | The brand gets the score at once but the full report later (at most 24 h). | An audit is not urgent. The 24 h limit keeps the wait bounded; after it the small model writes the report anyway. |
| **Two readings in a row before a level change** (ADR-001) | No flapping: every switch costs energy itself (loading a model). | The system reacts up to 10 minutes later (2 readings × 5 min). | One short spike is not worth a reconfiguration. SLO S6 (≤ 15 min) still holds. |
| **Zone switch to the greenest EU zone** (ADR-016, ADR-018) | llm-large runs where the grid is cleanest (e.g. NO instead of PL). | The model is downloaded once per zone; a move needs a second pod for a short time (rolling update); only EU/EEA zones. | Data stays in Europe. A 15 min cooldown and a 50 g minimum advantage stop moves that would cost more than they save. |
| **Carbon gate in CD** (ADR-012) | No image builds, deploys or AI evaluation on a RED grid. | A fix can wait up to an hour (hourly retry); urgent fixes need `force: true`. | Deploys are rarely urgent; the manual override covers the exceptions. |
| **CO₂ is estimated, not measured** (ADR-019) | No extra measuring tool inside the services (CodeCarbon conflicts with our httpx). | Absolute numbers are rough (one laptop, guessed power). | Comparisons (GREEN vs RED, small vs large, cache vs no cache) still hold, because every run uses the same formula. CodeCarbon measures the CI runs. |

## What it costs to be carbon-aware at all

- **Extra components:** Carbon Controller and Scaler run all the time. Both are small Python services that mostly wait; the controller makes one request per zone every 5 minutes.
- **Polling:** the controller asks Electricity Maps every 5 minutes and, since the review of 01.12., asks the Scaler again until a scale call was accepted. `/scale` is idempotent, so a repeated call makes no Kubernetes change.
- **Monitoring:** Prometheus scrapes every 5 seconds and Grafana runs all the time. We need it to *show* the saving; without numbers the claim would be empty.
- **More code to test:** every carbon rule has unit tests (CI coverage ≥ 90 %), which costs CI energy. CodeCarbon measures exactly this part.

## Where the saving is limited

- Kubernetes itself, the database and the network are not in our estimate.
- Everything runs on one laptop; real servers would have other power values.
- The carbon values in the demo and the SLO test are simulated, not the real grid.
- Right after RED → GREEN, llm-large may still be loading; the orchestrator counts the audit with the model that really matched (#32, ADR-019).
- On a laptop CPU, llm-large is too slow for the 120 s LLM limit and always falls back to llm-small (SLO run 02.12.2026). Then GREEN saves no quality, only the report timing differs.
- llm-small matches German product names badly (F1 0.32 on `modehaus` in RED): the energy saving costs quality on hard catalogues.

## Result

SLO run 02.12.2026 (T8 in the [SLO test report](slo-test-report.md)): per analysis 0.15 g instead of 0.34 g; over a simulated day
**56 % less CO₂** than the always-large baseline if only working time counts, **11 % less** if a loaded model uses as much
power as a working one. We did not measure the idle power, so the target (≥ 30 %) is met only under the first assumption.
