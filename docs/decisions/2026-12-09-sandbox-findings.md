# Sandbox findings (Epic fhir.epic.com, fake test patient)

Date: 2026-12-09. Plan 1, Task 8 / 8b. Sandbox data only.

## What worked
- SMART discovery, standalone launch with PKCE and patient selection.
- Full pull of 283 resources across Patient, Encounter, Observation, DiagnosticReport, DocumentReference, Binary, MedicationRequest, Condition and Procedure. No query was unavailable.
- `Condition?patient=` works without a category.
- Change detection is stable across consecutive syncs (`changed=0`) once the volatile field below is ignored.

## What we learned
| Finding | Consequence |
|---|---|
| A **public client gets no refresh token** | The app is now a confidential client with Persistent Access and rolling refresh tokens |
| Production only offers a **JWK Set URL** (no client secret) | `private_key_jwt` (RS384) for both environments. Keys live in the Keychain per `keychain_service`. Public JWKS on GitHub Pages: `docs/jwks-sandbox.json` (non-production), `docs/jwks.json` (production, created later with the real config) |
| Rolling refresh tokens rotate on every refresh | Verified that the new refresh token is saved immediately |
| Access token lifetime is about 60 min. No `*_expires_in` field for the refresh token | Refresh-token lifetime is unknown until the real account. `probe` reports what Epic sends |
| A MedicationRequest US Core medication-adherence `dateAsserted` changes on every read | Excluded from the content hash (`VOLATILE_SUBEXTENSIONS`) |
| Observation categories seen: `vital-signs` (257), `laboratory` (2) | Weight arrives as LOINC 29463-7 / 3141-9 under vital-signs |
| Notes: DocumentReference type "Progress Notes" (LOINC 11506-3), category `clinical-note`. Content comes as two Binary versions (`text/html`, `text/rtf`) | Plan 2 parses the HTML version |
| No Observation with an assessment category in the sandbox patient | The Assessments query category is still unknown. Decide after the real-account probe |

## Epic app settings (as configured)
- Audience: Patients. SMART v1, R4. Automatic Client Distribution: USCDI v3. Confidential client, Requires Persistent Access, Uses Rolling Refresh Tokens.
- **Final production API list (51, locked at "Ready for Production" on 2026-12-09):**
  - Read + Search:
    - AllergyIntolerance (Patient Chart)
    - Binary (Labs) (plus Binary.Read (Clinical Notes))
    - CarePlan (Encounter, Longitudinal)
    - CareTeam (Longitudinal CareTeam)
    - Condition (Care Plan Problem, Encounter Diagnosis, Health Concerns, Problems)
    - DiagnosticReport (Results)
    - DocumentReference (Clinical Notes, Labs)
    - Encounter (Patient Chart)
    - Goal (Patient)
    - Immunization (Patient Chart)
    - Medication (Organization Med List)
    - MedicationRequest (Signed Medication Order)
    - Observation (Assessments, Labs, Vital Signs)
    - Organization, Practitioner, PractitionerRole (Organizational Directory)
    - Patient (Demographics)
    - Procedure (Orders)
  - Removed by USCDI v3 auto-distribution: Radiology Results documents/Binary, MedicationAdministration, NutritionOrder, Device/DeviceUseStatement/Observation (Lines, Drains, Airways), ServiceRequest, Procedure (Surgeries), Location, Observation (Flowsheets, Newborn Delivery), Provenance.
  - Consequence: feeds, breathing support and medications given come from care-team notes. Imaging appears only as DiagnosticReport results. Encounter.location names won't resolve.
- **Parent observation (2026-12-09):** most daily information (weights, vitals, feeds, events) appears in care-team notes written by MDs, RNs and dietitians. Labs and imaging are now rare (about every two weeks). The notes AI step is the core of the dashboard.
- Redirect URIs: `http://localhost:8765/callback` (sandbox), `https://localhost:8765/callback` (production; needs local TLS before Task 9).

## Before the real-account check (Task 9): all done 2026-12-09
1. Local https callback: mkcert certificate + TLS on the login listener (Task 8c).
2. Production signing key; `docs/jwks.json` published; the Production JWK Set URL validated by Epic.
3. Epic form completed (Data Use Questionnaire answered, Terms URL), and the app marked Ready for Production.

## Production activation at the hospital (2026-12-15)
"Ready for Production" is not enough. Each hospital that requests the app (Sutter Health appeared in Manage Keys on the day we submitted) must be activated by the developer:
1. Open Build Apps, then Review & Manage Downloads, and find the hospital row (status "Not responded").
2. **Activate for Non-Production** first. Production stays disabled until this is done. Choose "JWK Set URL" and keep "Use app-level endpoint URIs".
3. **Activate for Production**, with the same choices, then confirm. The row changes to "Keys enabled".
4. Epic says the license can take up to 12 hours to become active. Until then Sutter's authorize endpoint returns the same generic "OAuth2 Error" it returns for an unknown client ID (a control test with random IDs gave identical pages). It was accepted on 2026-12-15.

The FHIR ID scheme (unconstrained, the default) is chosen at step 2 and applies to both environments.

## Task 9 real-account findings (2026-12-15, first hours; counts only, no content)
- Both children authorised; a full pull is about 1,400-1,600 resources per child and takes about 2m20s. Refresh tokens work. Epic reports no refresh-token lifetime.
- **Notes are the core and arrive daily.** The notes cover the whole life of each child (about 19 days at the time), every day has notes, and most days have 4 or more. The newest note was a few hours old. Types: Progress Notes (physician: neonatal medicine and pediatrics, about one per day), CarePlan Notes and Care Team Note (mostly no author role), Interdisciplinary Rounding, Lactation, Social Work, Therapy Evaluation, H&P, Procedures, and imaging reports as "Diagnostic imaging study".
- **Author role** is available per note as a NUCC taxonomy code in `DocumentReference.context.extension` (physician and RN seen). CarePlan and Care Team notes carry no role (about 70 per child, so their authors are still unidentified). About 60 distinct authors (all Practitioner references). The parents could not find dietitian notes by browsing MyChart, but that does not prove none exist: the no-role notes may include nutrition staff. **Resolved (notes explorer, 2026-12-15, Sonnet 5.5, 238 notes, about $2):** classifying every note by the profession stated in its text, the notes are physicians (daily progress notes, about one per child per day; also H&P, procedure, imaging reports), nurses (about 70 CarePlan/progress/rounding notes, mostly typed "CarePlan Notes" with no API role), therapists (the "Care Team Note" type is therapy: music, developmental, PT/OT/SLP), respiratory therapists, lactation, social work, and **dietitian/nutrition notes (8 in total, typed "CarePlan Notes" with no API role, each mentioning weight and feeding)**. That is why they were hard to find by browsing. Profession is AI-derived from the text and unverified beyond spot checks; about 10% of notes are "unknown".
- Facts in the notes (share of notes): feeding 85%, family update/plan 85%, lines/tubes 77%, respiratory support 71%, status change/event 42%, weight 39% (about 32 weights per child, more than the roughly 21 structured weight Observations), medications 35%, labs/imaging results 26%, discharge planning 13%. Vitals appear in 39% of notes; the structured Observations hold far more vitals, so use Observations for vitals and notes for feeds, events, weights, plans.
- Topics seen in 2+ notes (candidate dashboard content): apnea of prematurity and bradycardia events, feeding readiness and progression (parenteral nutrition, oral stimulation, breastfeeding, pumping), jaundice monitoring, head ultrasound and eye exam/screening, developmental care and therapy (music, massage, positioning, skin to skin, state regulation, noise sensitivity), parent education, emesis, anemia monitoring.
- Cost: about $0.009 per note on Sonnet 5.5 (2,336 input / 277 output tokens for one note), so new notes cost cents per day.
- **Structured vitals exist** in Observation (vital-signs): heart rate, respiratory rate, SpO2, temperature, blood pressure, and weight (about 21 values), head circumference and length (a handful). Labs are about 110 Observations plus DiagnosticReports.
- **Nothing returned** for MedicationRequest, Condition, CarePlan, Immunization etc. Medications, feeds and breathing support must come from notes. No assessment-type Observation categories exist, so the open "Assessments" question is closed.
- **Each sync reports changed=25 per child, and they are all `Binary.data`** (note content), nothing else. Decision for Plan 2: do not hash Binary data for change detection. Fetch a Binary once, and again only when its DocumentReference version changes (this also shortens the sync from minutes to seconds). Check amendments: an addendum shows as a changed DocumentReference (authenticator extension).
- Release lag is still unmeasured; it needs a note that first appears after the first sync.
- Tooling added: `nicu probe` (roles, categories, key vitals, note age buckets) and `nicu changes` (changed field paths only), both counts-only.

Next: lag measurement, then the notes AI exploration (Claude API) and the go/no-go.
