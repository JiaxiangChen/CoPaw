---
status: accepted
---

# Chat Search Uses Dedicated Content Events

Swe emits dedicated search events for newly produced visible user questions and assistant replies after message persistence. Emission is asynchronous and tolerates occasional missed indexing to keep conversation writes independent of log delivery. Deployment-side collection indexes the events in Elasticsearch and exposes a message search API. Independent Agent Observability retains its metadata event contract under [ADR 0047](0047-independent-agent-observability-uses-metadata-logs.md).

MySQL supplies current title matches and determines whether every Elasticsearch candidate still exists and belongs to the requesting tenant, user, and selected Agent. Elasticsearch may retain indexed text after Chat deletion, while the database check governs the visibility of search results and snippets.

A dedicated deployment switch governs Chat Search queries and search event emission independently of Agent Observability capture.
