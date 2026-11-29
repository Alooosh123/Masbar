# MISBAR MVP — PRD Implementation Plan and Baseline Audit

**Reference:** `MISBAR_MVP_PRD_v0.1.pdf` (26 pages, version 0.1, draft dated 29 November 2026)  
**Implementation branch:** `feature/misbar-prd-mvp-phased-20261129`  
**Baseline:** `main` at `2da26be1d8fd3d760a54611a634afc58809dd995`  
**Status:** Phases 1–4 complete and CI-verified. Phase 5 browser speech UX improvements underway; real STT provider/dialect acceptance remains blocked by open decisions.  
**Authority:** The PRD is the scope authority. Unresolved decisions remain open; this plan does not resolve them by assumption.

## 1. Scope lock

The MVP is one Arabic RTL technician journey over **up to three agreed pilot parts and one approved maintenance manual**:

1. Capture or upload one part image and provide a question by local-dialect voice or Arabic text.
2. Validate inputs and image clarity; transcribe voice to text.
3. Identify the part and return a confidence score. A result below 85% is not confirmed.
4. Require the technician to confirm or correct the part before any maintenance content is displayed.
5. Retrieve evidence from the approved manual with its source and page.
6. Display safety and isolation warnings before maintenance steps. If warnings cannot be retrieved or validated, block all steps.
7. Display only documented steps, each traceable to the manual and page.
8. Abstain with a clear reason when the image, question, identification, retrieval evidence, or safety evidence is insufficient.

### Explicit exclusions

No accounts/authentication feature work, payments, enterprise/ERP integration, smart glasses, offline mode, noise suppression, voice interruption, inventory/spare-parts workflows, broad multi-manual/multi-equipment expansion, personal-data collection, or location tracking. No autonomous agent is added: the documented design is a fixed pipeline.

### Handling the recent additions without scope creep

- Image context text and richer visual/OCR description may assist image understanding, but cannot bypass part identification, the technician confirmation gate, approved-manual retrieval, or safety-first ordering.
- Bilingual voice controls and local audio replay are supplementary UI improvements. They do not count as completion of the PRD voice requirement unless a real speech-to-text path produces a transcript for the same request. Browser support and device tests must be reported honestly.
- No-image symptom diagnosis is not part of the PRD MVP: image and question are mandatory inputs (FR-004). Keep the recent no-image dialogue out of this implementation branch unless the PRD is formally revised.
- Visual description/OCR must report only legible observations and uncertainty. It cannot claim a model, serial number, part number, or fault that is not visibly supported.

## 2. Baseline audit — current `main`

### Existing foundations observed

- FastAPI backend and React frontend are present.
- A structured equipment/component knowledge base, deterministic assistant orchestration, confidence gating, safety guard, and session state machine already exist.
- The safety guard checks equipment/component association, confidence, verification evidence, and LOTO-related execution constraints.
- A chat endpoint and image/voice UI foundations exist.
- CI includes backend tests, frontend production build, and Docker compose build/runtime smoke checks.
- The current catalog contains 6 components across 2 equipment models and sample component records. The repository tree has no approved pilot-manual PDF; the existing sample JSON is not proof that the PRD's three pilot parts and one approved manual have been selected or approved.
- Retrieval currently uses the local `HybridRetriever`; no Qdrant integration is present in the baseline tree, although Qdrant is the documented team decision.
- The current vision providers are Cohere/OpenAI VLM adapters plus a mock; the PRD's team decision is OpenCV + YOLO. No YOLO weights, classes, training images, or selected pilot set are supplied. CI uses `VISION_PROVIDER=mock` and `DEMO_MODE=true`.
- The browser frontend has live speech-recognition controls, but no backend speech-to-text adapter/recorded-audio transcription service is present in the baseline. The speech engine is an open PRD decision.
- The current chat journey asks the technician to choose an equipment model before identification. The PRD says image and question are mandatory and leaves equipment-name/model fields open (OD-13); do not assume the technician must know the model.

### Gaps and risks to close

1. **Pilot data is not settled:** PRD OD-03 leaves the three pilot parts and approved manual open. Existing sample catalog entries must not be represented as approved pilot data.
2. **Manual evidence must be authoritative:** the existing JSON knowledge-base path is not by itself proof of an approved, page-accurate OEM manual. Verify provenance, page mapping, reviewed scopes, and warning coverage before enabling procedure output.
3. **Vision requirement:** current mainline includes a vision adapter and mock fallback architecture; verify real-vs-simulated status, returned confidence, image clarity behavior, out-of-set rejection, and the 85% gate end to end.
4. **Confirmation gate:** verify that no warning or procedure content can appear before the technician confirms/corrects the part, including all chat and direct API routes.
5. **RAG traceability:** verify ingestion, page metadata preservation, part+question filtering, retrieval mismatch rejection, and source/page citation on every displayed answer.
6. **Safety fail-closed:** verify missing/unvalidated warnings block all steps, and that backend enforcement cannot be bypassed through frontend navigation or API calls.
7. **Voice path:** PRD FR-002/FR-005 require a spoken dialect question to be transcribed and processed. A local recording/replay control or browser-only recognition is not sufficient evidence of a complete recording-to-transcript integration.
8. **Response contract:** PRD Section 17 proposes a stable response shape with status, simulation flag, part, question, warnings, answer, sources, validation, abstention, and error. Compare existing API models/routes and add compatibility without breaking the established safe workflow.
9. **Arabic RTL and failure UX:** test all mandatory screens and service failures; no unverified content may be rendered after CV, speech, RAG, or API failures.
10. **Privacy/scope:** remove or keep out of this MVP any account/conversation-history/personal-data behavior that conflicts with FR-026 and AC-M11. Do not silently add retention; OD-11 remains open.
11. **Acceptance evidence:** current CI success is software automation evidence only. It does not establish live camera, microphone, speech service, OCR, approved-manual accuracy, or field acceptance.

## Progress update — 29 November 2026

### Phase 3 preflight
- The baseline already contains an authorized-manual ingestion path, page-preserving PDF text index, lexical search, citations, and manual-quality tests.
- This does **not** complete Phase 3: Qdrant/vector retrieval is not integrated, OCR is not available, and no approved pilot manual or three-part mapping has been supplied.
- No manual is indexed or promoted to approved evidence during this phase without the required permission and approval inputs.

### Phase 4 implementation in progress
- Added an additive stable response envelope to the chat API: request id, status, simulated flag, part/confidence/confirmation, question/input mode, warnings, documented answer steps, sources, validation, abstention, and error.
- The legacy response fields remain in place for the existing UI.
- Voice-transcribed requests now carry `input_mode=voice`; typed requests default to `text`.
- Contract mapping only exposes manual citations when the session reference is marked verified; unverified warnings have no fabricated source, and answer steps remain empty unless a verified reference and procedure availability exist.
- Regression tests added for missing-question abstention and simulated identification with voice input.
- **Verification:** GitHub Actions run #356 passed: 146 backend tests, frontend production build, Docker image build, and runtime smoke test. This run includes the stable HTTP 503 error envelope and its regression test. CI verifies software/fixture behavior only; Phase 4 is code-and-CI complete, while real manual/evidence acceptance remains blocked by Phase 3 inputs.

## 3. Phased implementation sequence

### Phase 1 — Scope and baseline audit (current)
- Freeze scope against Sections 8, 10–19, 21–24, 28 and 31.
- Inspect current backend, frontend, knowledge data, adapters, routes, and tests.
- Map existing implementation to each MUST requirement and record blocked/open decisions.
- Create a clean implementation branch from `main`, not stacked on account/auth work.
- **Done when:** audit and phase plan are committed; baseline CI and known limitations are recorded; no unrelated feature work is introduced.

### Phase 2 — Core request contract and four-stage journey (implemented; CI verified)
- Align image + question request validation and error behavior.
- Added a persistent technician part-confirmation flag, confirmation endpoint, UI confirmation control, and backend gates preventing safety/procedure output before confirmation.
- Implement/verify capture/upload, processing state, part identification + confidence, and technician confirm/correct.
- Enforce 85% as the documented confidence gate unless a higher-priority approved decision changes it.
- No warning or procedure before confirmation.
- **Verification:** GitHub CI run 338 passed: 144 backend tests, frontend production build, Docker image build and runtime smoke test. This is fixture/CI evidence, not real camera or live-provider acceptance.
- **Done when:** TS-01, TS-02, TS-05, TS-11 and AC-M1/AC-M6/AC-M7 pass on test fixtures; simulation is visibly and structurally declared.

### Phase 3 — Approved manual ingestion and RAG (blocked on approved inputs)
- Verify the single approved manual and pilot-part mapping once supplied/confirmed. No approved manual or selected pilot parts were found in the repository baseline.
- Parse/index the manual while preserving page numbers and source identity; use the documented Qdrant decision.
- Retrieve by confirmed part + normalized question; reject mismatched or weak evidence.
- Add deterministic citations and page mapping; do not invent embedding/chunking/relevance thresholds where OD-04/OD-07/OD-09 remain unresolved.
- **Done when:** TS-03, TS-06, TS-07, TS-08 pass; every displayed answer carries the exact manual and page; no evidence produces abstention.

### Phase 4 — Safety-first output and stable response contract
- Make safety/isolation warning retrieval a prerequisite to procedure output.
- Fail closed if warnings are absent, unverified, or the safety guard fails.
- Return the Section 17 response shape consistently for success, abstention, and error.
- Label any mocked CV/RAG component in both UI and API.
- **Done when:** TS-10/TS-12 and AC-M3/AC-M4/AC-M5/AC-M9/AC-M10 pass; zero steps are returned on a safety failure.

### Phase 5 — Voice, Arabic UX, and bounded recent enhancements
- Current progress: browser Arabic speech recognition already supports permission, no-speech, network, missing-device and generic error handling; empty transcripts are rejected and typed fallback is available. The composer now explicitly explains when the browser does not support speech recognition. Development login UI is temporarily bypassed in local DEV builds only; backend `AUTH_REQUIRED` remains independently configured and no user/session is impersonated.
- Still blocked: Complete the real speech-to-text flow for the selected dialect and typed Arabic fallback.
- Show transcription failure clearly; do not process an empty/unintelligible transcript.
- Complete Arabic RTL journey and service error states.
- Keep image context/OCR and no-image symptom collection strictly supplementary and non-operational as defined in Section 1.
- **Done when:** TS-04/TS-09 and AC-M8 pass; real-vs-simulated status is documented per component; no device capability is claimed without device testing.

### Phase 6 — Acceptance testing, evidence, and MVP handoff
- Run TS-01 through TS-12 and all mandatory AC-M criteria.
- Produce detection/abstention test log and record exact real/simulated component status.
- Perform Android/Desktop camera, gallery and microphone checks where devices are available.
- Verify citation accuracy against the approved manual page by page.
- Prepare the demo video and presentation deliverables only from verified results.
- **Done when:** all unblocked mandatory criteria pass; blocked criteria and open decisions are explicitly listed; no merge/deploy occurs without separate authorization.

## 4. Open decisions — do not guess

The following PRD decisions remain open or conflicted and must be tracked:

- OD-01 / C-02: governing version of Section 01 and associated scope/KPI differences.
- OD-02 / C-01: response-time target (10 seconds vs 850 ms) and measurement span.
- OD-03: approved manual, its language, and the three pilot parts.
- OD-04 / C-05: manual language and Arabic-query retrieval strategy.
- OD-05: dialect(s) and terminology source.
- OD-06: speech-to-text engine and real/mock status.
- OD-07: LLM, embedding model, and hosting.
- OD-08: CV classes, training data, detection/classification choice, clarity method, and accuracy target.
- OD-09: retrieval relevance threshold and passage count.
- OD-10: definition/source of safety warnings when the manual lacks them.
- OD-11 / C-07: conversation saving and retention.
- OD-12: correction mechanism for wrong part identification.
- OD-13 / C-06: equipment/model input fields.
- OD-14 / C-13: whether part number and torque are mandatory outputs (if shown, only from the manual).
- OD-15 / C-10: CV/RAG fallback order.
- OD-16 / C-11: exact real/simulated status of every component.
- OD-18: supported devices, browsers, and hosting.
- OD-19: supervisor instructions/evaluation criteria/schedule.
- OD-20: recognition, retrieval, citation, and transcription targets.

## 5. Acceptance traceability checklist

| PRD item | Implementation check |
|---|---|
| FR-001, FR-004 | One image capture/upload; image and question validation; clear failure message |
| FR-002, FR-005, FR-009 | Voice transcription; 85% confidence gate; low-confidence abstention |
| FR-003 | Typed Arabic follows same processing path |
| FR-007, FR-008, FR-010 | Up to 3 pilot parts; identify and confirm/correct before content |
| FR-011–FR-014 | Query formulation, approved manual ingestion, RAG, exact citations |
| FR-015–FR-017 | Warnings first; block on warning failure; structured result |
| FR-019–FR-021 | Abstention, no-reference message, no speculative instructions |
| FR-022–FR-026 | Arabic RTL, clear errors, visible simulation labels, minimal data |
| AC-M1–AC-M12 | Mandatory acceptance gates, including deliverables and privacy |

## 6. Verification rules

- A passing CI run proves only the checks executed by that workflow.
- Mock output must be labelled `simulated=true` and visibly marked in the UI.
- Sample/test knowledge is never promoted to verified OEM evidence by code.
- No numeric KPI is invented where the PRD says Target Not Defined or records a conflict.
- No new equipment, manuals, user roles, account features, or autonomous agents are added.
- Each phase is committed separately and validated before the next phase.
- No merge or production deployment is part of this execution without explicit approval.
