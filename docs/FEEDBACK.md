# Resolution feedback and postmortems

In local development set `ENABLE_INCIDENT_MANAGEMENT=true` and a dedicated
`INCIDENT_MANAGEMENT_TOKEN` in the backend environment. Restart the backend
to create the investigation_feedback table. Use the incident detail view,
choose **Resolve with feedback**, select a confirmed candidate and category,
and describe the fix. The token goes in the Authorization bearer header.
All writes below require the same development, loopback and management
checks as status changes. Hosted and public demo clients hide the form.

The form moves an open incident to INVESTIGATING first. If the next
request fails, the incident remains investigating. The second request
uses `PATCH /api/incidents/{id}/status` and persists the resolution and
feedback together. For example, given order-service as a candidate and
a partly correct prediction, send

```json
{
  "status": "RESOLVED",
  "feedback": {
    "root_cause_service": "order-service",
    "category": "config",
    "resolution": "Restored the previous routing configuration.",
    "prediction_rating": "partly",
    "change_cause": "none",
    "notes": "No change history available.",
    "action_items": ["Validate route targets before deploy."]
  }
}
```

- Incident detail supplies candidate_services, suspect_changes and the optional prediction. Category accepts config, hardware, database, time, conflict, code, dependency, capacity or network.
- Rate an available prediction correct, partly or wrong. Omit the rating or use null for an unavailable prediction. Use yes with a numeric suspect change_id for a confirmed cause, no for a rejected attribution, or none for no assessment.
- Resolution is required. Resolution and notes each allow 4,000 characters. Up to ten action items can contain 500 characters each. All three fields pass through redaction before storage. Avoid private material because incident readers can view redacted feedback.
- Status-only requests remain supported. To backfill a resolved incident, POST the inner feedback object to `/api/incidents/{id}/feedback`. One immutable record per incident preserves the prediction and suspects at submission, even across reopening. Duplicate submissions return 409. Use status-only updates for repeat resolutions.
- Each submission exports a local training case and indexes a HistoricalIncident with source resolved_incident in the configured knowledge store. Install the optional RAG dependencies and provision the embedding model for indexing. Similarity searches for the originating incident exclude its own document. If either operation fails, the resolution stays saved. Check indexed and exported in detail and POST `/api/incidents/{id}/feedback/retry` to retry pending work.

## Reading results

**Download postmortem** uses `GET /api/incidents/{id}/postmortem.md`.
The Markdown template renders recorded timestamps, suspect labels,
investigation events, observed service and endpoint counts, confirmation,
resolution and action items. Counts cover candidate services from first
through last seen and can include concurrent incidents. Verify actual
customer impact before publishing. The draft uses no LLM.

The overview uses `GET /api/feedback/summary` for totals and UTC resolution
days. Accuracy counts exact first-ranked service matches among saved
predictions. Human ratings are separate counts. Confirmation counts each
likely change on assessed incidents once, with credit only for the selected
change. A dash means no eligible observations.

See [the feedback export](DATAGEN.md#feedback-training-cases) for training.
