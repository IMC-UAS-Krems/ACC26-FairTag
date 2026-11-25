# FairTag
**Same fabric. Same price.**
 
FairTag helps fashion brands audit their own pricing. An analyst selects a brand, and FairTag finds equivalent women's and men's basic items (e.g. plain T-shirts, jeans, hoodies), compares their prices and material compositions, and calculates a transparent **pricing-equity score** for each pair, product type and the whole catalogue.
 
FairTag only analyses: it does not change or suggest prices. It is developed and tested on **synthetic catalogues** (no web scraping).
 
The system is **carbon-aware**: depending on the carbon intensity of the electricity grid, it reuses saved reports, switches between a large and a small LLM, and defers non-urgent report generation to greener periods.
 
> Project for *ACC1ILV AI Architecture and Cloud Computing*, IMC Krems, WS 2026/27.
## Team members
| Member | Area (preliminary) |
|---|---|
| Jessica Iozo | Carbon-aware behaviour |
| Lucía Obregón | Infrastructure & operations, project skeleton |
| Irena Shaleva | Data & AI agent |

## Documentation
- [Architecture (specification, use cases, ADRs)](architecture.md)

## Diagrams
- [Component diagram](diagrams/component/component_diagram.png)
- [Use case diagram](diagrams/use%20case/use_case_diagram.png)
- [Sequence diagram 1](diagrams/sequence/sequence_diagram1.png)
- [Sequence diagram 2](diagrams/sequence/sequence_diagram2.png)

## Repository structure (preliminary)
```
docs/                 documentation
├── README.md         this file
├── architecture.md   specification, use cases, ADRs
├── adr/              one file per ADR (planned)
├── carbon/           carbon-aware design (planned)
└── diagrams/         UML diagrams (PlantUML + PNG)
src/                  source code (planned)
tests/                tests (planned)
data/                 synthetic catalogues and generator (planned)
k8s/                  Kubernetes manifests (planned)
.github/workflows/    CI/CD pipeline (planned)
```

## Status
- [x] Checkpoint 1 – Architecture (31 Oct 2026)
- [ ] Checkpoint 2 – Implementation, Kubernetes deployment, CI/CD, monitoring, carbon-aware scaling
