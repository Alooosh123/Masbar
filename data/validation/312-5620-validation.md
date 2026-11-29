# MISBAR 312-5620 Knowledge Validation Matrix

**Date:** 2026-11-29  
**Overall:** Conflict unresolved; no OEM-verified claims supplied.

This validation record supplements, and does not replace or overwrite, the existing component record in `data/kb/cat_c15_fuel_system.json`. The prior C15 ACERT candidate identity remains preserved as a separate claim.

| Claim | Status | Source type | Limit |
|---|---|---|---|
| Solenoid / Pump Solenoid Valve candidate | PRELIMINARY | Commercial references | No exact source URL/reference provided |
| Associated pump 326-4635 | PRELIMINARY | Commercial references | Association not confirmed |
| Caterpillar 320D | PRELIMINARY | Commercial references | Serial/order applicability unknown |
| C6.4 / C6.6 | PRELIMINARY | Commercial references | Applications not confirmed |
| C9 Common Rail Injector identity | UNVERIFIED | Conflicting claim | Identity conflict unresolved |
| CR200 pump association | UNVERIFIED | Forum claim | Not authoritative |
| C15 ACERT compatibility | NOT FOUND | Supplied sources | No compatibility evidence |
| Physical specs / diagnostics / resistance | NOT FOUND | Supplied sources | No values or diagnostic evidence |
| Repair / maintenance procedures | NOT FOUND | Supplied sources | No procedure evidence |
| Torque | NOT FOUND | Supplied sources | No torque specification |

## Required answer behavior
- For **What is 312-5620?**, show candidate identities and a clear conflict alert; do not pick one as fact.
- For **Does it fit C15 ACERT?**, answer NOT FOUND / compatibility not established.
- For specs, resistance, diagnostics, removal/install, repair or torque: state NOT FOUND; do not invent values or steps.
- Keep claims individually sourced and status-tagged; source URLs/pages are null because they were not supplied.
- Only authoritative OEM documentation plus documented review may upgrade a claim to VERIFIED.

## Structured source record
The machine-readable companion is `data/validation/312-5620-claims.json`.

## Verification caveat
This change records the supplied preliminary material and protects against silently conflating conflicting identities. It does **not** add authoritative Caterpillar evidence, nor does it establish that the runtime RAG pipeline reads this validation directory. Runtime integration and tests remain a required follow-up unless separately implemented and verified.
