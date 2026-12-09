---
title: NICU Dashboard — Terms and Privacy
---

# NICU Dashboard: Terms and Privacy

NICU Dashboard is a private, single-family tool. It is not offered to the public.

**Who can use it.** Only the parents who operate it, signing in with their own MyChart account and the proxy access their hospital has given them for their own children.

**What it accesses.** With the account holder's permission, given on the hospital's own MyChart sign-in page, it reads the children's records through the hospital's standard patient-access API (FHIR). It is read-only. It never writes to, or changes, any hospital record.

**Where the data goes.**
- Records are stored in a database on the family's own computer.
- The text of clinical notes is sent to an AI service (the Anthropic Claude API, under the family's own account) to produce summaries. Nothing else is sent anywhere.
- Data is not sold, shared or used for advertising.
- The family's dashboard is reachable only by people the parents have approved.

**Revoking access.** The account holder can revoke the app's access at any time from MyChart. Running `nicu wipe` deletes all locally stored data and sign-in tokens.

**No medical advice.** The dashboard summarizes and highlights what the record says. It does not give medical advice. The care team is the authority on the children's care.

**Contact.** Questions go to the repository owner through GitHub.
