---
name: dfm-analysis
description: Use when analyzing injection-molded or die-cast part manufacturability from STEP/STP CAD, reserved Parasolid x_t input, PDF engineering drawings, or PNG/JPG drawing images with the built-in dfm_project and dfm_analysis tools.
license: MIT
metadata:
  hermes:
    tags: [DFM, manufacturing, STEP, CAD, engineering-drawing]
    requires_toolsets: [dfm]
---

# DFM Analysis

Manage every analysis as a durable DFM project. Treat tools as the source of engineering facts; use conversation to clarify intent and explain evidence.

For questions about the current ontology or rule-set version, call
`dfm_project` with `action=ontology_status`. Its installed-workspace response is
the sole runtime source of truth. Never search or read the bundled
`tools/dfm/scopes/*/ontology_snapshot*.json` files to answer a current-version
question; those files are initialization seeds, not installed runtime state.

## Workflow

The control boundary is
`Agent -> discover/OCR -> Agent interpretation -> validated persistence -> plan -> start`.
Discovery and planning are deterministic service operations. The Agent must
inspect the frozen DiscoverySnapshot, persisted analysis plan, and capability
before deciding whether execution is valid. Starting a plan does not bypass
those decisions or return control to the Agent Loop from inside the worker.

1. Call `dfm_project` with `create`, unless continuing a known `project_id`. An explicit new analysis or reanalysis is a new project even when the STEP/STP file has identical content or path. Do not reuse a file name or digest as a create idempotency key. Keep the old project and its results intact, and do not carry over engineering facts unless the user explicitly confirms them for the new analysis. Do not pass `process` to `create`: the project's default process is routing state, not a confirmed engineering fact.
2. Call `dfm_project` with `add_input` for every STEP/STP, reserved Parasolid x_t, or drawing `@file:` reference. When the external OCCT executable is available, STEP intake may return a `viewer_manifest`; Desktop opens it in the 3D viewer. An accepted x_t intake does not mean its geometry reader is available; inspect capability before planning. NX/Parasolid development is deferred and is not the production path for the current milestone.
3. Call project `status`. Inspect the input mode and every analyzer `capability`.
4. Call `dfm_analysis` with `discover` without a `process` argument. Process, model units, and pull direction are startup facts: each remains open until the user answers its bound `clarify` question, which confirms the fact atomically. Never infer the process from the request, part shape, file name, default adapter, or ontology publication.
   - If it returns `agent_interpretation_required`, call `drawing_context` for each pending drawing input. Read every page listed in `available_pages` before submitting anything. Using the **current Hermes conversation model**, organize the complete set of facts explicitly present in those OCR fragments: title-block identity and tolerances, material and surface requirements, dimensions, and every numbered or lettered technical Note. Preserve each independent Note as its own `global_note` observation instead of collapsing or selecting only facts needed by current rules. Do not call a second model endpoint. Submit all structured proposals together with `submit_observations`, the exact `fragment_id` evidence, and the `expected_revision` returned by the latest context. Submit an empty array only when the complete drawing contains no explicit supported fact. The service owns IDs, status, source policy, validation, and persistence. Rerun `discover`.
   - If it returns `agent_fusion_required`, call `fusion_context`. Use only the returned Observation, Feature, and Region IDs. Submit defensible semantic target proposals with `submit_fusion_links`, or an empty array when the drawing does not establish a target. The service validates geometry relationships and derives candidate/ambiguous status; the Agent never confirms a FusionLink. Rerun `discover`.
   - If it returns `status=clarification_required`, it is a hard stop: do **not** answer the questions yourself or call `confirm_fact`. Call the bound Hermes `clarify` tool for each open question so Desktop shows its blocking question panel; each user response is confirmed atomically. Follow its `next_action`: after the startup facts, call `discover` once; after analysis facts, call `plan` directly against the existing snapshot.
   - If it returns `status=discovery_review_required`, the 3D viewer has entered editable Discovery review. Call `clarify` once with the same `dfm_project_id`, `dfm_discovery_review=true`, and any non-empty placeholder question; omit choices because the bound tool owns the fixed wording and confirmation choice. It waits for the user and atomically confirms the latest saved viewer edits. Follow the returned `next_action`; plan when the service permits it. A pending local proposal blocks only the calculations that depend on it, and must not hold back unrelated ready fragments.
5. Geometry recognition is one business phase after the user confirms the main draw direction. Inspect the three independent review categories: structural features, surface annotations, and forming proposals. A local proposal contains its main-direction undercut surfaces (`undercut_geometry_refs`), forming surfaces (`geometry_refs`), mechanism (`slider`, `lifter`, or `undetermined`), and exit direction. Alternative `candidate_solutions` are not active until selected. Keep the same Feature IDs inside local ranges; do not require a second discovery round after confirmation.
   - Use `review_context` to get current IDs and revisions. Use `update_forming_scope_geometry` with `face_role=undercut` or `forming` to edit the appropriate face collection. Save partial local proposals with `stage_forming_direction` and `forming_scope`; omitted values are preserved and a null direction explicitly clears it. A draft is not a confirmed proposal.
   - Confirm a whole `forming_scope` review group only after the user accepts a known mechanism, nonempty forming surfaces, and exit direction. Use `confirm_discovery` for saved proposals or `revise_forming_scopes` for an explicit complete user submission. Confirm structural features separately. Do not infer missing mechanism/direction or invoke `analyze_forming_scope` as a mandatory second round.
   - Follow `next_action` and plan fragment dependencies: unrelated ready calculations can continue while a local proposal waits. User edits revise the snapshot and invalidate only affected results.
   Inspect the returned DiscoverySnapshot summary, exact `feature_counts`, Observation/FusionLink status counts, Region coverage, provider statuses, and open analysis clarifications. Ask only the process adapter's returned missing analysis facts. Do not repeat `discover` after answering analysis-only facts; `plan` validates snapshot freshness and will request Discovery if needed.
6. Call `dfm_analysis` with `plan`, without a `process` argument. The confirmed process Fact selects the adapter; before confirmation, a new project uses `injection` only as a routing default
   and the `injection.default` publication identified by the installed workspace
   ontology returned by project status. Do not substitute a version copied from the bundled
   initialization seed. Die casting currently exposes only its
   approved topology gate. Inspect the returned process, scope version, input hashes, operation and RuleBinding counts,
   ontology snapshot ID, DiscoverySnapshot reference, selected Check/Rule IDs, and capability. Explain blocked checks and assumptions before
   execution. Use `analyzer_key=occt_cpp_external` or `pythonocc_internal` only when explicitly selecting that backend; otherwise retain the configured geometry backend. Material and pull direction remain user-confirmed facts—never substitute ABS or `+Z` for a missing answer.
   - If planning returns `status=no_applicable_checks`, stop without calling `start`. Use the returned `ontology` identity and `published_check_ids`: published checks may exist, but none of their released rules for the discovered features is fully backed by supported Geometric IDs. Do not call the discovery catalog version the rule-set version. Do not run unrelated geometry calculators and do not describe unevaluated checks as passing.
7. Call `start` only with the analysis plan returned by `plan` (never the discovery plan) and only when the selected capability is `available`. Preserve its `run_id`.
8. `start` is non-blocking. Immediately save the returned `run_id` and follow its `next_action`; do not call `dfm_project status` to poll an active run. For an HTML-capable STEP run (PDF drawing optional), call `report_context` with `wait_seconds=180` and `report_view=overview` so the same Agent turn can wait efficiently without terminal sleeps or rapid status polling. If it returns `ready=false` for a running run, retry with the same `report_view` only after a meaningful wait or when the user resumes the run. If it returns a terminal failed/blocked/cancelled run with `next_action=status`, inspect and explain that failure; do not retry report editing. The desktop gateway also sends a same-conversation report-ready continuation when the background worker reaches `reporting`; treat that notification as a request to complete `report_context` and queue `render_html` immediately, without waiting for another user message. While the run is reporting, use the stage and readiness flags to track it. A fact preview can open while AI is working and this is not success. After submitting the interpretation once, follow the returned `next_call` to wait for completion without polling status, reading the pages again or resubmitting. `render_html` is also non-blocking: it returns `accepted=true` while JobManager renders the report and emits progress/completion notifications. Never say that the pipeline is complete and never call `result` before the run reaches `succeeded` with `report.html` attached. The Agent must never cancel a DFM run; cancellation is reserved for an explicit user-interface action. Runs that do not advertise HTML Runtime support retain the existing background behavior and may complete without HTML.
9. When `report_context` returns `ready=true`, follow the returned schema. For `interpretation_overview` use only the listed facts and representative issue numbers to write concise category paragraphs and a summary in the user's language. Submit `dfm-html-llm/v2` once via `render_html`. Only use `detail_call` if further evidence is needed. If `context_records` are returned instead, read every `context_records` page by following its exact `next_call` until `context_complete=true`; do not use terminal/read-file to fetch the artifact. For paginated v2, reconstruct `context` by path and text offset, then submit the same v2 interpretation. Never replace frozen facts. The following instructions apply to legacy v1 only. Each record contains a JSON `path` and its `value`; combine subtrees under `runtime` and collect the complete `required_issue_ids` set across all pages. Concatenate split text by `text_offset` without omitting any drawing note. The editor projection retains numeric outcomes, coverage, uncertainties and narrative facts; display geometry is represented by counts and assignment classes while the HTML renderer keeps the full Runtime server-side. Only after all pages are read may you call `render_html`. When a PDF drawing is present, treat `runtime.drawing_semantics.observations` as the sole drawing-semantic source for reporting; without a drawing the observations array is empty. Do not call `drawing_context` or reinterpret OCR during this report stage. The **current Hermes conversation model is the final report editor**, not a field copier: synthesize a concise, professional management summary; explain the evaluated risks; prioritize actionable optimization steps; and translate/localize the report prose into the user's language (Chinese for a Chinese request). Preserve part numbers, standard codes, rule IDs, numeric values, operators, units, and backend/version identifiers exactly. Organize only those persisted observations and deterministic Runtime facts into the exact `dfm-html-llm/v1` structure, preserving the complete set of Runtime issue IDs. Faithfully cover every persisted `global_note` value in `part.technical_note`; the Notes may be translated and grouped by topic for readability, but none may be silently omitted or changed in meaning. Clearly qualify engineering implications as analysis when they are not explicit drawing facts, and do not claim that an unevaluated check passed. Call `dfm_analysis` with `action=render_html`, the same `run_id`, and that complete editorial object as `llm_content`. The HTML generator receives this Agent summary plus deterministic Runtime data; it must never infer actual values, thresholds, rule IDs, severity, evidence paths, or new findings from prose. For either version, after the action returns `accepted=true`, rely on the background completion notification or use `status` after a meaningful wait; do not rapidly poll. Only this successful action moves the run to `succeeded`/100%, after its background job finishes and validates the HTML. Then call `result`, present the returned `report.html` as the primary human-readable report, and retain JSON/Markdown for traceability. Do not call a second model endpoint and do not bypass this step with mechanically copied Runtime text.
10. Call `dfm_analysis` with `action=context` and a returned `check_id` only when
   you need to explain that Check, its Factors, or its candidate rules. Treat this
   bounded response as the semantic source; do not infer ontology relationships
   from names and do not request the complete ontology when one Check is enough.

## Capability handling

- `dependency_missing`: explain the missing backend (the current PythonOCC/VTK reference worker, the external `dfm-geometry` executable, or optional python-pptx reporting) and suggest `hermes dfm doctor`; never install automatically.
- `not_implemented` or `unsupported_capability`: state the limitation and offer supported partial analysis.
- `disabled`: ask the user to configure and enable the capability in a new session.
- `unhealthy`: preserve project and Run IDs and report diagnostics.

PythonOCC STEP geometry is a non-certified reference backend and remains
available. The separately developed `dfm-geometry` executable is connected as
an `experimental` OCCT C++ Objective backend through versioned contracts; it
must not be presented as certified production capability, and it must never
silently fall back to PythonOCC. Every objective backend must return
Measurement, ScalarField, RenderScene, and TopologyMap; Hermes alone performs
Evaluation, evidence rendering, Finding, and reporting.
The initial die-casting scope remains a topology gate. Do not run injection
thresholds under a die-casting label. If the
user requests machining, sheet metal, or another process, report
`unsupported_capability` and the supported process list. Parasolid x_t remains
an explicit reserved capability; the NX path is deferred and must not block the
OCCT C++ STEP milestone.
Drawing OCR and Agent interpretation run during Discovery. Drawing-only
objective geometry execution remains unavailable; mixed projects route
objective calculations to the configured geometry backend.

## Engineering integrity

- Never invent measurements, thresholds, risk scores, Findings, or successful checks.
- Never invent engineering standards, standard codes, drawing requirements, or
  claim that the default wall/draft scope is a customer or regulatory standard.
- Never convert visual impression or model inference into a confirmed engineering fact.
- Never submit an Observation without exact OCR fragment evidence, or a
  FusionLink with identifiers absent from `fusion_context`.
- Never claim a STEP-only check ran against drawing-only input.
- Never treat a technical test artifact as a production DFM conclusion.
- Prefer explicit unavailable or blocked results over guesses.

## Recovery

After interruption, call project `status`, then run `status` with the recorded IDs. Do not create a replacement project or duplicate Run unless the user requests a new revision.

For a failed or slow run, inspect the `diagnostics.events`,
`diagnostics.stdout`, and `diagnostics.stderr` paths returned by run status.
Partial artifacts remain attached to the Run even when it times out. Never
automatically start a replacement Run after timeout.
