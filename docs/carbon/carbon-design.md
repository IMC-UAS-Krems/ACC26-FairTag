# Carbon-aware behaviour – design

## 1. Carbon policy
 
We check the carbon intensity of the grid (gCO₂/kWh) every 5 minutes. The real values come from Electricity Maps (zone AT). For the demo we use a simulator that gives values between 50 and 450.
 
Depending on the value the system is in one of three levels:

| Level | Carbon intensity | Model | llm-large | Full report |
|---|---|---|---|---|
| GREEN | below 150 | large | running | created right away |
| AMBER | 150 to 300 | small | running, but not used | added to the queue |
| RED | above 300 | small | switched off | added to the queue |

In GREEN the scheduler also works through the queue.
 
Some extra rules:

- The level only changes if we get the new value 2 times in a row (10 min). Otherwise the system would switch all the time when the value is around 150 or 300.
- If we get no value at all (API and simulator down), we use AMBER. That way the system keeps running but uses less energy.
- A report waits max. 24 hours in the queue. After that it is created with the small model.

Why 150 and 300? In Austria the average in 2025 was 169 gCO₂/kWh, the hourly values were between about 20 and 424, and the worst daily average was about 348 (Electricity Maps). So GREEN means "better than average" and RED means "really bad". The simulator range (50 to 450) is close to the real Austrian values. All numbers can be changed in the config.

## 2. SLOs

Saving CO₂ should not make the system unusable, so these targets have to hold in every level:

| | What | GREEN | AMBER | RED |
|---|---|---|---|---|
| S1 | API available | 99 % | 99 % | 99 % |
| S2 | Saved report returned | under 2 s | under 2 s | under 2 s |
| S3 | New score returned | under 2 min | under 2 min | under 2 min |
| S4 | Full report ready | under 5 min | max. 24 h | max. 24 h |
| S5 | Matching quality (F1) | 0.95 | 0.90 | 0.90 |
| S6 | Time until the system reacts to a new level or zone | max. 15 min | | |

S2 and S3 are measured as p95 (95 of 100 requests). S3 is a first guess, we will adjust it after we measured how fast the models really are.
 
## 3. Measuring CO₂

- CodeCarbon measures energy (kWh) and CO₂ (gCO₂e) for every analysis.
- We save each measurement together with the level and the model, and show it in Grafana.
- Goal: over a simulated day, FairTag should produce at least 30 % less CO₂ than a version that always uses the large model and creates every report right away.
 
## 4. Carbon Controller

The Carbon Controller is its own small service in Kubernetes with a REST API. All the carbon rules are only in here. The other parts just ask it and get an answer.

![Carbon Controller component diagram](../diagrams/component/carbon_controller_component.png)

It has five parts:

- **Signal Provider:** gets the carbon intensity every 5 min (Electricity Maps, or the simulator if that does not work)
- **Policy Engine:** decides GREEN, AMBER or RED
- **Scaler:** turns llm-large on or off (1 or 0 replicas)
- **Zone Selector:** moves llm-large to the greenest zone (see section 5)
- **Metrics Exporter:** gives the values to Prometheus

What other components can ask:

| Endpoint | Who asks | Example answer |
|---|---|---|
| `GET /carbon/tier` | Orchestrator | `{"tier": "small"}` |
| `GET /carbon/status` | Orchestrator, Web UI | `{"level": "AMBER", "intensity": 210, "zone": "AT", "source": "simulated"}` |
| `GET /carbon/queue-allowed` | Cron job | `{"allowed": false}` (true in GREEN or after 24 h) |
| `GET /metrics` | Prometheus | carbon intensity, level, llm-large replicas, number of zone switches |

What the Carbon Controller needs itself:

- Electricity Maps API (carbon intensity for AT, DE, FR, NO, PL)
- electricity price per zone (simulated for the demo)
- the simulator as fallback
- Kubernetes API, to scale and move llm-large (needs the right permissions, Lucía sets this up)

Thresholds, intervals, zones etc. are set with environment variables, nothing is hard-coded.

## 5. Switching the zone

The Carbon Controller does not only change *when* and *with which model* something runs, but also *where*. It moves llm-large to the country with the cleanest electricity at the moment. This is checked again and again, not just once at the start.

In minikube every node stands for one country (label `zone=AT`, `zone=NO`, `zone=PL` ...). The simulator gives each zone its own value. We only use EU/EEA countries so the data stays under European law.

Rules:

- check every 5 min
- the main criterion is the lowest CO₂, not the price (cheap electricity can still come from coal)
- if two possible zones are less than 50 gCO₂/kWh apart, we take the cheaper one
- we only switch if the other zone is at least 50 gCO₂/kWh better than the current one, because loading the model again also costs energy
- the other zone has to be better 2 times in a row (10 min)
- max. one switch every 15 min

To switch, the Zone Selector changes the node selector of llm-large. Kubernetes then starts the new pod on the other node and stops the old one, so the service keeps running.

Example:

| Time | AT | NO | PL | llm-large runs in | |
|---|---|---|---|---|---|
| 10:00 | 180 | 220 | 650 | AT | AT is the greenest |
| 10:05 | 190 | 90 | 640 | AT | NO is 100 better, first check |
| 10:10 | 185 | 85 | 630 | NO | second check, switch to NO |
| 10:15 | 120 | 95 | 600 | NO | AT is only 25 worse, so we stay |

## Sources

- Electricity Maps, Grid Review 2025: Austria. https://www.electricitymaps.com/grid-in-review-2025/austria
 
